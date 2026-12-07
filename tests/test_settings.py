"""Settings saved with a command, the keys kept in the keychain, and the price settings.

Every store is a temporary folder, and the keychain is the in-memory stand-in tests/helpers.py puts in place:
no test reaches a real keychain, a real home folder or the network. Anything shaped like a key below is
assembled from parts.
"""

import io
import json
import logging
import os
import stat
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

from parsica_chronicle import enrich, keychain, settings
from parsica_chronicle.__main__ import main
from parsica_chronicle.config import ApiKey, ConfigError, load
from parsica_chronicle.llm import PRICES, KeyRing, Link, ModelChain, cost_usd, price
from parsica_chronicle.providers import PROVIDERS
from parsica_chronicle.worker import Worker

from fakes import KEY_A, FakeTransport, good_output, ok_reply
from helpers import (TOKEN, MemoryKeychain, at_a_terminal, make_ctx, ok, open_session, owner_only, record_id,
                     temp_store_path)

ANTHROPIC_SHAPED = "sk-ant-api" + "03-" + "A" * 24          # shaped like a key, assembled, not a real one
TYPED_KEY = "typed-key-" + "q" * 24                         # what a person types at the prompt in these tests

logging.getLogger("parsica_chronicle.worker").addHandler(logging.NullHandler())
logging.getLogger("parsica_chronicle.worker").propagate = False


def env_for(store, **extra):
    return {"CHRONICLE_STORE_PATH": str(store), **extra}


class Run:
    """The command line, in a clean environment that holds only what a test gives it."""

    def __init__(self, store):
        self.store = Path(store)

    def __call__(self, *argv, tty=False, typed=None, **env):
        with mock.patch.dict(os.environ, env_for(self.store, **env), clear=True), \
                redirect_stdout(io.StringIO()) as out, mock.patch("sys.stderr", new_callable=io.StringIO) as err, \
                at_a_terminal(tty), mock.patch("getpass.getpass", return_value=typed) as prompt:
            code = main(list(argv))
        self.prompted = prompt.call_count
        return code, out.getvalue(), err.getvalue()

    def saved(self):
        return settings.read(self.store)


class FileTests(unittest.TestCase):
    def setUp(self):
        self.store = Path(temp_store_path())

    def test_no_file_is_no_settings_and_a_written_one_reads_back(self):
        self.assertEqual(settings.read(self.store), {})
        where = settings.write(self.store, {"CHRONICLE_PROVIDER": "openai", "CHRONICLE_MODEL": "Some-Model",
                                            settings.KEYCHAIN: []})
        self.assertEqual(where, self.store / "settings.json")
        self.assertEqual(settings.read(self.store), {"CHRONICLE_PROVIDER": "openai", "CHRONICLE_MODEL": "Some-Model"})
        self.assertTrue(where.read_text(encoding="utf-8").endswith("}\n"))
        if os.name == "posix":
            self.assertEqual(stat.S_IMODE(where.stat().st_mode), 0o600)
        else:
            self.assertTrue(owner_only(where))                          # an access list of its own, its owner's
        self.assertEqual([p.name for p in self.store.iterdir()], ["settings.json"])     # no temporary file left

    def test_what_the_file_may_hold(self):
        refused = {
            "an unknown name": {"CHRONICLE_TOKENS": "x" * 30},
            "a key's name": {"OPENAI_API_KEY": "x"},
            "a number": {"CHRONICLE_MODEL": 7},
            "a keychain entry that is no key name": {settings.KEYCHAIN: ["not a name"]},
            "a value shaped like a key": {"CHRONICLE_MODEL": ANTHROPIC_SHAPED},
        }
        for case, data in refused.items():
            with self.subTest(case=case), self.assertRaises(settings.SettingsError) as caught:
                settings.write(self.store, data)
            self.assertNotIn(ANTHROPIC_SHAPED, str(caught.exception))
        self.assertFalse((self.store / "settings.json").exists())

    def test_a_file_it_cannot_use_is_refused_with_its_name(self):
        where = self.store / "settings.json"
        where.write_text("{not json", encoding="utf-8")
        with self.assertRaises(settings.SettingsError) as caught:
            settings.read(self.store)
        self.assertIn("is not valid JSON; fix it, or delete it to start again", str(caught.exception))
        where.write_text(json.dumps(["a list"]), encoding="utf-8")
        with self.assertRaises(settings.SettingsError):
            settings.read(self.store)
        where.write_text(json.dumps({"CHRONICLE_MODEL": ANTHROPIC_SHAPED}), encoding="utf-8")
        with self.assertRaises(ConfigError) as caught:                      # the service refuses to start on it
            load(env_for(self.store, CHRONICLE_TOKENS=TOKEN))
        self.assertIn("looks like an Anthropic API key", str(caught.exception))
        self.assertNotIn(ANTHROPIC_SHAPED, str(caught.exception))

    def test_the_environment_wins_even_when_it_is_empty(self):
        saved = {"CHRONICLE_MODEL": "saved-model", "CHRONICLE_EFFORT": "high"}
        merged = settings.effective({"CHRONICLE_MODEL": "env-model", "CHRONICLE_EFFORT": ""}, saved)
        self.assertEqual((merged["CHRONICLE_MODEL"], merged["CHRONICLE_EFFORT"]), ("env-model", ""))


class LoadTests(unittest.TestCase):
    def setUp(self):
        self.store = Path(temp_store_path())
        self.keychain = MemoryKeychain()
        patcher = mock.patch.object(keychain, "BACKEND", self.keychain)
        patcher.start()
        self.addCleanup(patcher.stop)

    def save(self, **values):
        settings.write(self.store, values)

    def load(self, **env):
        return load(env_for(self.store, **env), need_tokens=False)

    def test_saved_settings_apply_and_the_environment_wins(self):
        self.save(CHRONICLE_PROVIDER="openai", CHRONICLE_MODEL="saved-model", CHRONICLE_EFFORT="high")
        config = self.load(OPENAI_API_KEY=KEY_A)
        self.assertEqual((config.provider, config.model, config.effort), ("openai", "saved-model", "high"))
        config = self.load(OPENAI_API_KEY=KEY_A, CHRONICLE_MODEL="env-model")
        self.assertEqual(config.model, "env-model")
        self.assertEqual(self.load(CHRONICLE_PROVIDER="none").background, False)

    def test_saved_settings_the_service_cannot_use_stop_it(self):
        self.save(CHRONICLE_PROVIDER="google")                              # a provider with no default model
        with self.assertRaises(ConfigError) as caught:
            self.load()
        self.assertIn("CHRONICLE_MODEL is not set", str(caught.exception))

    def test_a_key_saved_in_the_keychain_is_read_only_when_the_file_says_so(self):
        self.keychain.saved[(keychain.SERVICE, "OPENAI_API_KEY")] = TYPED_KEY
        self.save(CHRONICLE_PROVIDER="openai", CHRONICLE_MODEL="m")
        self.assertEqual(self.load().api_keys, ())
        self.assertEqual(self.keychain.reads, [])                           # not recorded, so never opened
        settings.write(self.store, {**settings.read(self.store), settings.KEYCHAIN: ["OPENAI_API_KEY"]})
        config = self.load()
        self.assertEqual([(key.label, key.value) for key in config.api_keys], [("keychain", TYPED_KEY)])
        self.assertNotIn(TYPED_KEY, repr(config))
        self.assertEqual(self.keychain.reads, ["OPENAI_API_KEY"])
        with_env = self.load(OPENAI_API_KEY=KEY_A)                         # the environment wins, unread
        self.assertEqual([(key.label, key.value) for key in with_env.api_keys], [("default", KEY_A)])
        self.assertEqual(self.keychain.reads, ["OPENAI_API_KEY"])
        load(env_for(self.store), need_tokens=False, read_keychain=False)
        self.assertEqual(self.keychain.reads, ["OPENAI_API_KEY"])

    def test_a_fallback_providers_key_comes_from_the_keychain_too(self):
        self.keychain.saved[(keychain.SERVICE, "GEMINI_API_KEY")] = TYPED_KEY
        self.save(CHRONICLE_PROVIDER="openai", CHRONICLE_MODEL="m", CHRONICLE_FALLBACK_MODELS="google=g",
                  keychain=["GEMINI_API_KEY"])
        config = self.load(OPENAI_API_KEY=KEY_A)
        self.assertEqual([key.label for key in config.endpoint("google").keys], ["google/keychain"])

    def test_a_keychain_that_fails_gives_no_key_and_says_why(self):
        self.save(CHRONICLE_PROVIDER="openai", CHRONICLE_MODEL="m", keychain=["OPENAI_API_KEY"])
        config = self.load()
        self.assertEqual(config.api_keys, ())
        self.assertEqual(config.notes, ("OPENAI_API_KEY was saved in the keychain, but the keychain no longer "
                                        "holds it",))
        broken = MemoryKeychain(fail=RuntimeError("locked by the user"))
        with mock.patch.object(keychain, "BACKEND", broken):
            config = self.load()
        self.assertEqual(config.api_keys, ())
        self.assertEqual(config.notes, ("OPENAI_API_KEY was saved in the keychain, but the keychain could not be "
                                        "read (RuntimeError: locked by the user)",))
        with mock.patch.object(keychain, "BACKEND", None), mock.patch.dict("sys.modules", {"keyring": None}):
            config = self.load()
        self.assertIn("the keyring package is not installed", config.notes[0])

    def test_the_price_settings(self):
        self.assertIsNone(self.load().price)
        config = self.load(CHRONICLE_PRICE_IN="0.25", CHRONICLE_PRICE_OUT="2")
        self.assertEqual(config.price, (0.25, 2.0))
        self.assertEqual(self.load(CHRONICLE_PRICE_IN="0", CHRONICLE_PRICE_OUT="0").price, (0.0, 0.0))
        for env, why in (({"CHRONICLE_PRICE_IN": "1"}, "CHRONICLE_PRICE_IN is set and CHRONICLE_PRICE_OUT is not"),
                         ({"CHRONICLE_PRICE_OUT": "1"}, "CHRONICLE_PRICE_OUT is set and CHRONICLE_PRICE_IN is not"),
                         ({"CHRONICLE_PRICE_IN": "-1", "CHRONICLE_PRICE_OUT": "1"}, "must be a price"),
                         ({"CHRONICLE_PRICE_IN": "1e3", "CHRONICLE_PRICE_OUT": "1"}, "must be a price"),
                         ({"CHRONICLE_PRICE_IN": "200000", "CHRONICLE_PRICE_OUT": "1"}, "must be a price")):
            with self.subTest(env=env), self.assertRaises(ConfigError) as caught:
                self.load(**env)
            self.assertIn(why, str(caught.exception))


class PriceTests(unittest.TestCase):
    def test_the_table_matches_a_name_or_its_dated_id_and_nothing_else(self):
        self.assertEqual(price("claude-haiku-5-5"), (0.10, 0.50))
        self.assertEqual(price("claude-fable-5-2"), (8.00, 40.00))
        self.assertEqual(price("claude-haiku-4-5-20251001"), (1.00, 5.00))
        self.assertEqual(price("claude-opus-4-8@20260101"), (5.00, 25.00))
        for name in ("claude-opus-5-6", "claude-sonnet-5-5-preview", "claude-haiku-5-5x", "gpt-6-luna"):
            self.assertIsNone(price(name), name)                            # never a near name's price

    def test_a_given_price_wins_over_the_table(self):
        self.assertEqual(cost_usd("claude-haiku-5-5", 1_000_000, 0), 0.10)
        self.assertEqual(cost_usd("claude-haiku-5-5", 1_000_000, 1_000_000, rate=(1.0, 2.0)), 3.0)
        self.assertEqual(cost_usd("gpt-6-luna", 1_000_000, 1_000_000, rate=(1.0, 2.0), provider="openai"), 3.0)
        self.assertEqual(cost_usd("any-model", 2_000_000, 0, rate=(0.5, 0.5), provider="openai"), 1.0)

    def test_openai_and_google_have_tables_of_their_own(self):
        self.assertEqual(price("gpt-6-luna", "openai"), (0.10, 0.50))
        self.assertEqual(price("gpt-5.4-mini", "openai"), (0.75, 4.50))
        self.assertEqual(price("gemini-3.5-flash-lite", "google"), (0.30, 2.50))
        self.assertEqual(price("gemini-3.1-pro-preview", "google"), (2.00, 12.00))
        self.assertEqual(price("openai/gpt-oss-20b", "groq"), (0.075, 0.30))
        self.assertEqual(cost_usd("openai/gpt-oss-120b", 1_000_000, 1_000_000, provider="groq"), 0.75)
        self.assertEqual(cost_usd("gpt-6-luna", 1_000_000, 1_000_000, provider="openai"), 0.60)
        self.assertEqual(cost_usd("gemini-2.5-flash-lite", 2_000_000, 1_000_000, provider="google"), 0.60)

    def test_a_table_is_read_only_for_calls_to_its_own_provider(self):
        # The same model through another provider costs something else, and Azure names a model by its deployment.
        for model, provider in (("gpt-6-luna", "anthropic"), ("gpt-6-luna", "azure"), ("gpt-6-luna", "openrouter"),
                                ("gpt-6-luna", "custom"), ("claude-haiku-5-5", "openai"),
                                ("claude-haiku-5-5", "google"), ("claude-haiku-5-5", "openrouter"),
                                ("gemini-3.5-flash-lite", "openai"), ("gemini-3.5-flash-lite", "groq"),
                                ("gemini-3.5-flash-lite", "ollama"), ("gpt-6-luna", "no-such-provider")):
            with self.subTest(model=model, provider=provider):
                self.assertIsNone(price(model, provider))
                self.assertIsNone(cost_usd(model, 1000, 1000, provider=provider))
                self.assertIsNone(cost_usd(model, 1000, 1000, provider=provider, asked=model))
        self.assertEqual(sorted(PRICES), ["anthropic", "google", "groq", "openai"])
        self.assertIsNone(price("openai/gpt-oss-120b", "openai"))           # Groq's name for it, on OpenAI's API
        self.assertIsNone(price("gpt-oss-120b", "groq"))                    # Groq names it with its maker in front
        self.assertLessEqual(set(PRICES), set(PROVIDERS))                   # a table belongs to a provider that exists

    def test_only_anthropics_names_take_a_date_and_no_table_takes_a_near_name(self):
        for model, provider in (("gpt-6-luna-20260930", "openai"), ("gpt-6-luna-2026-09-30", "openai"),
                                ("gpt-6-luna-pro", "openai"), ("gpt-6", "openai"), ("GPT-6-LUNA", "openai"),
                                ("gemini-3.5-flash-lite-20260930", "google"), ("gemini-3.5-flash-lite-preview", "google"),
                                ("gemini-3.5", "google"), ("models/gemini-3.5-flash-lite", "google")):
            with self.subTest(model=model):
                self.assertIsNone(price(model, provider))

    def test_a_fuller_answered_name_is_priced_as_the_name_asked_for(self):
        # An API may answer under a dated edition of the model it was called by.
        self.assertEqual(cost_usd("gpt-6-luna-2026-09-30", 1_000_000, 0, provider="openai", asked="gpt-6-luna"), 0.10)
        self.assertEqual(cost_usd("models/gemini-3.5-flash-lite", 1_000_000, 0, provider="google",
                                  asked="gemini-3.5-flash-lite"), 0.30)
        # With no name asked for, or one the table does not have either, the dollars stay unknown.
        self.assertIsNone(cost_usd("gpt-6-luna-2026-09-30", 1_000_000, 0, provider="openai"))
        self.assertIsNone(cost_usd("gpt-9-2027-01-01", 1_000_000, 0, provider="openai", asked="gpt-9"))
        self.assertIsNone(cost_usd("gpt-6-luna-2026-09-30", 1_000_000, 0, provider="azure", asked="gpt-6-luna"))
        # The answered name's own price comes before the asked name's, and a given price before both.
        self.assertEqual(cost_usd("gpt-6-sol", 1_000_000, 0, provider="openai", asked="gpt-6-luna"), 2.00)
        self.assertEqual(cost_usd("gpt-6-luna-2026-09-30", 1_000_000, 0, rate=(3.0, 9.0), provider="openai",
                                  asked="gpt-6-luna"), 3.00)

    def test_every_row_is_a_price_that_could_be_real(self):
        for provider, table in PRICES.items():
            self.assertTrue(table, provider)
            for model, row in table.items():
                with self.subTest(provider=provider, model=model):
                    tokens_in, tokens_out = row
                    self.assertTrue(0 < tokens_in < tokens_out <= 100)      # dollars per million: output costs more
                    self.assertEqual(model, model.strip().lower())
                    self.assertEqual(price(model, provider), row)

    def test_a_link_with_a_price_counts_dollars(self):
        attempts = []
        chain = ModelChain(on_attempt=attempts.append, links=(
            Link("m", "m", FakeTransport(default=ok_reply("m", tokens=(1_000_000, 500_000))),
                 KeyRing((ApiKey("default", KEY_A),)), None, "openai", (1.0, 4.0)),))
        chain.run(system="s", user="u", schema={}, max_tokens=10, validate=lambda d: d)
        self.assertEqual(attempts[0].cost_usd, 3.0)

    def test_a_link_without_a_price_uses_its_providers_table_under_the_name_asked_for(self):
        def spent(provider, asked, answered):
            attempts = []
            chain = ModelChain(on_attempt=attempts.append, links=(
                Link(asked, asked, FakeTransport(default=ok_reply(answered, tokens=(1_000_000, 500_000))),
                     KeyRing((ApiKey("default", KEY_A),)), None, provider),))
            chain.run(system="s", user="u", schema={}, max_tokens=10, validate=lambda d: d)
            return attempts[0].cost_usd

        self.assertEqual(spent("openai", "gpt-6-luna", "gpt-6-luna"), 0.35)
        self.assertEqual(spent("openai", "gpt-6-luna", "gpt-6-luna-2026-09-30"), 0.35)     # a dated edition answered
        self.assertEqual(spent("google", "gemini-3.5-flash-lite", "gemini-3.5-flash-lite"), 1.55)
        self.assertIsNone(spent("azure", "gpt-6-luna", "gpt-6-luna"))                       # a deployment's name
        self.assertIsNone(spent("openai", "a-model-of-tomorrow", "a-model-of-tomorrow"))

    def test_the_estimate_uses_the_given_price_or_the_providers_table(self):
        store = make_ctx().store
        self.assertIsNone(enrich.estimate(store, "some-model", 1000, provider="openai")["dollars"])
        self.assertEqual(enrich.estimate(store, "some-model", 1000, rate=(1.0, 1.0), provider="openai")["dollars"], 1.5)
        # 900 tokens in and 600 out for each call, by the guess: 0.00039 dollars a call on gpt-6-luna.
        self.assertEqual(enrich.estimate(store, "gpt-6-luna", 1000, provider="openai")["dollars"], 0.39)
        self.assertIsNone(enrich.estimate(store, "gpt-6-luna", 1000, provider="azure")["dollars"])

    def test_the_worker_prices_a_listed_model_with_no_price_setting(self):
        ctx = make_ctx(CHRONICLE_PROVIDER="openai", CHRONICLE_MODEL="gpt-6-luna", OPENAI_API_KEY=KEY_A)
        ctx.store.use_secrets(ctx.config.tokens)
        sid = open_session(ctx)
        record_id(ok(ctx, "memory_record", session=sid, kind="fact", source="stated", text="A fact to describe"))
        answered = "gpt-6-luna-2026-09-30"                                  # the API answers under a dated edition
        worker = Worker(ctx.store, ctx.config,
                        FakeTransport(default=ok_reply(answered, good_output(), tokens=(1_000_000, 250_000))),
                        poll_seconds=0.05)
        self.addCleanup(worker.stop, 2)
        self.assertTrue(worker.run_once())
        [usage] = ctx.store.usage_by_day(1)
        self.assertEqual((usage["cost_usd"], usage["calls_without_price"]), (0.225, 0))
        self.assertIsNone(worker.status()["price"])                         # no price setting: the table's is used

    def test_the_worker_prices_the_main_model_and_says_so(self):
        ctx = make_ctx(CHRONICLE_PROVIDER="openai", CHRONICLE_MODEL="some-model", OPENAI_API_KEY=KEY_A,
                       CHRONICLE_PRICE_IN="1", CHRONICLE_PRICE_OUT="4")
        ctx.store.use_secrets(ctx.config.tokens)
        sid = open_session(ctx)
        record_id(ok(ctx, "memory_record", session=sid, kind="fact", source="stated", text="A fact to describe"))
        worker = Worker(ctx.store, ctx.config,
                        FakeTransport(default=ok_reply("some-model", good_output(), tokens=(1_000_000, 250_000))),
                        poll_seconds=0.05)
        self.addCleanup(worker.stop, 2)
        self.assertTrue(worker.run_once())
        [usage] = ctx.store.usage_by_day(1)
        self.assertEqual((usage["model"], usage["cost_usd"], usage["calls_without_price"]), ("some-model", 2.0, 0))
        self.assertEqual(worker.status()["price"], {"in": 1.0, "out": 4.0, "model": "some-model"})


class CommandTests(unittest.TestCase):
    def setUp(self):
        self.run = Run(temp_store_path())
        self.keychain = MemoryKeychain()
        patcher = mock.patch.object(keychain, "BACKEND", self.keychain)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_settings_on_a_new_store(self):
        code, out, _err = self.run("settings")
        self.assertEqual(code, 0)
        self.assertIn("(nothing saved yet)", out)
        self.assertIn("The background work is off: no model is called.", out)

    def test_the_provider_list_and_a_provider_that_needs_more(self):
        code, out, _err = self.run("provider")
        self.assertEqual(code, 0)
        self.assertIn("azure           Azure OpenAI: key AZURE_OPENAI_API_KEY; needs a model and an address", out)
        self.assertIn("bedrock         Amazon Bedrock: key AWS_BEARER_TOKEN_BEDROCK, or AWS's own credentials; "
                      "needs a model", out)
        code, out, err = self.run("provider", "azure")
        self.assertEqual((code, out), (2, ""))
        self.assertIn("chronicle provider azure --model NAME --address URL", err)
        self.assertFalse((self.run.store / "settings.json").exists())
        code, _out, err = self.run("provider", "mystery")
        self.assertEqual(code, 2)
        self.assertIn("CHRONICLE_PROVIDER must be one of none, anthropic, openai", err)

    def test_a_provider_and_its_model_in_one_step(self):
        code, out, _err = self.run("provider", "openai", "--model", "Some-Model")
        self.assertEqual(code, 0)
        self.assertIn("Saved CHRONICLE_PROVIDER: openai", out)
        self.assertIn("The service reads it when it next starts.", out)
        self.assertEqual(self.run.saved(), {"CHRONICLE_PROVIDER": "openai", "CHRONICLE_MODEL": "Some-Model"})
        code, out, _err = self.run("settings", OPENAI_API_KEY=KEY_A)
        self.assertIn("provider   openai", out)
        self.assertIn("Some-Model", out)
        self.assertIn("OpenAI (OPENAI_API_KEY): set in the environment", out)
        self.assertIn("The service would start with these settings.", out)
        self.assertNotIn(KEY_A, out)

    def test_each_setting_shows_sets_and_clears(self):
        self.run("provider", "openai", "--model", "first")
        self.assertEqual(self.run("model")[1], "model: first (saved)\n")
        self.assertEqual(self.run("model", "second")[0], 0)
        self.assertEqual(self.run("model", CHRONICLE_MODEL="env-model")[1], "model: env-model (from the environment)\n")
        code, out, _err = self.run("model", "third", CHRONICLE_MODEL="env-model")
        self.assertIn("CHRONICLE_MODEL is also set in the environment, and the environment wins", out)
        self.assertEqual(self.run("model", "--clear")[0], 0)               # OpenAI's default model applies
        self.assertEqual(self.run("fallbacks", "fallback-one", "google=fallback-two")[0], 0)
        self.assertEqual(self.run.saved()["CHRONICLE_FALLBACK_MODELS"], "fallback-one, google=fallback-two")
        self.assertEqual(self.run("fallbacks", "none")[0], 0)
        self.assertEqual(self.run("fallbacks", "--clear")[0], 0)
        self.assertNotIn("CHRONICLE_FALLBACK_MODELS", self.run.saved())
        self.assertIn("'mystery' is not a provider", self.run("fallbacks", "mystery=m")[2])
        self.assertEqual(self.run("effort", "Minimal")[0], 0)
        self.assertEqual(self.run.saved()["CHRONICLE_EFFORT"], "minimal")
        self.assertEqual(self.run("effort", "default")[0], 0)              # default: send none
        self.assertIn("CHRONICLE_EFFORT must be one of", self.run("effort", "turbo")[2])
        self.assertIn("must start with https", self.run("address", "http://api.example.test/v1")[2])
        self.assertEqual(self.run("address", "https://proxy.example.test/v1")[0], 0)
        self.assertEqual(self.run("address", "https://g.example.test/v1", "--provider", "google")[0], 0)
        self.assertEqual(self.run.saved()["CHRONICLE_GOOGLE_BASE_URL"], "https://g.example.test/v1")
        self.assertIn("'mystery' is not a provider", self.run("address", "https://x.example.test", "--provider",
                                                              "mystery")[2])
        self.assertEqual(self.run("address", "--clear")[0], 0)
        self.assertNotIn("CHRONICLE_BASE_URL", self.run.saved())

    def test_the_price(self):
        self.run("provider", "openai", "--model", "m")
        self.assertIn("price: not set.", self.run("price")[1])
        self.assertIn("give two prices", self.run("price", "1")[2])
        self.assertIn("must be a price", self.run("price", "1", "lots")[2])
        self.assertEqual(self.run("price", "0.25", "2")[0], 0)
        self.assertEqual(self.run("price")[1], "price: 0.25 in, 2 out, in US dollars per million tokens (saved)\n")
        self.assertIn("0.25 in, 2 out, per million tokens", self.run("settings")[1])
        self.assertEqual(self.run("price", "--clear")[0], 0)
        self.assertNotIn("CHRONICLE_PRICE_IN", self.run.saved())

    def test_changing_the_provider_clears_what_belonged_to_the_one_before(self):
        self.run("provider", "openai", "--model", "m")
        self.run("effort", "high")
        self.run("price", "1", "2")
        self.run("address", "https://g.example.test/v1", "--provider", "google")
        code, out, _err = self.run("provider", "anthropic")
        self.assertEqual(code, 0)
        self.assertIn("Cleared CHRONICLE_MODEL", out)
        self.assertEqual(self.run.saved(), {"CHRONICLE_PROVIDER": "anthropic",
                                            "CHRONICLE_GOOGLE_BASE_URL": "https://g.example.test/v1"})
        self.run("model", "claude-sonnet-5")
        self.assertEqual(self.run("provider", "none")[0], 0)              # switching off keeps them
        self.assertEqual(self.run.saved()["CHRONICLE_MODEL"], "claude-sonnet-5")

    def test_a_value_shaped_like_a_key_is_refused_and_never_shown(self):
        self.run("provider", "openai", "--model", "m")
        code, out, err = self.run("model", ANTHROPIC_SHAPED)
        self.assertEqual(code, 2)
        self.assertIn("looks like an Anthropic API key", err)
        self.assertNotIn(ANTHROPIC_SHAPED, out + err)
        self.assertEqual(self.run.saved()["CHRONICLE_MODEL"], "m")

    def test_settings_say_when_the_service_would_refuse_them(self):
        settings.write(self.run.store, {"CHRONICLE_PROVIDER": "google"})     # written by hand, not by a command
        code, out, _err = self.run("settings")
        self.assertEqual(code, 1)
        self.assertIn("The service would refuse to start with these settings: CHRONICLE_MODEL is not set", out)

    def test_a_key_is_typed_at_a_hidden_prompt_and_kept_in_the_keychain(self):
        self.run("provider", "openai", "--model", "m")
        code, out, err = self.run("key", tty=True, typed=TYPED_KEY)
        self.assertEqual(code, 0, err)
        self.assertEqual(self.run.prompted, 1)
        self.assertIn("Saved the key for OpenAI in this computer's keychain, as OPENAI_API_KEY.", out)
        self.assertNotIn(TYPED_KEY, out + err)
        self.assertEqual(self.keychain.saved, {(keychain.SERVICE, "OPENAI_API_KEY"): TYPED_KEY})
        saved = self.run.saved()
        self.assertEqual(saved[settings.KEYCHAIN], ["OPENAI_API_KEY"])
        self.assertNotIn(TYPED_KEY, (self.run.store / "settings.json").read_text(encoding="utf-8"))
        self.assertEqual(self.keychain.reads, [])
        out = self.run("settings")[1]
        self.assertIn("OpenAI (OPENAI_API_KEY): saved in the keychain", out)
        self.assertEqual(self.keychain.reads, [])                           # shown without reading it
        config = load(env_for(self.run.store), need_tokens=False)
        self.assertEqual([(key.label, key.value) for key in config.api_keys], [("keychain", TYPED_KEY)])
        code, out, _err = self.run("key", "--remove")
        self.assertEqual((code, out), (0, "Removed the key for OpenAI from the keychain.\n"))
        self.assertEqual((self.keychain.saved, self.run.saved().get(settings.KEYCHAIN)), ({}, None))
        self.assertEqual(self.run("key", "--remove")[1], "There was no key for OpenAI in the keychain.\n")

    def test_a_key_is_never_taken_without_a_terminal_or_without_a_keychain(self):
        self.run("provider", "openai", "--model", "m")
        code, _out, err = self.run("key")
        self.assertEqual((code, self.run.prompted), (2, 0))
        self.assertIn("run it in your own terminal. It never takes a key from a pipe or from the command line", err)
        with mock.patch.object(keychain, "BACKEND", None), mock.patch.dict("sys.modules", {"keyring": None}):
            code, _out, err = self.run("key", tty=True, typed=TYPED_KEY)
        self.assertEqual((code, self.run.prompted), (2, 0))                 # said before the key is typed
        self.assertIn('the keyring package is not installed (pip install "parsica-chronicle[keychain]")', err)
        self.assertIn("set OPENAI_API_KEY in the environment instead", err)
        fail_type = type("Keyring", (), {"__module__": "keyring.backends.fail"})
        no_keychain = mock.Mock(get_keyring=mock.Mock(return_value=fail_type()))
        with mock.patch.object(keychain, "BACKEND", no_keychain):
            code, _out, err = self.run("key", tty=True, typed=TYPED_KEY)
        self.assertEqual((code, self.run.prompted), (2, 0))
        self.assertIn("this computer has no keychain the keyring package can reach", err)
        for typed, why in (("", "nothing was typed"), ("two words", "does not look like one key")):
            code, _out, err = self.run("key", tty=True, typed=typed)
            self.assertEqual(code, 2)
            self.assertIn(why, err)
        self.assertEqual(self.keychain.saved, {})
        self.assertEqual(self.run("key", "mystery", tty=True)[0], 2)

    def test_a_key_needs_a_provider(self):
        code, _out, err = self.run("key", tty=True, typed=TYPED_KEY)
        self.assertEqual(code, 2)
        self.assertIn("name the provider the key is for, such as: chronicle key openai", err)
        self.assertEqual(self.run("key", "google", tty=True, typed=TYPED_KEY)[0], 0)
        self.assertEqual(self.keychain.saved, {(keychain.SERVICE, "GEMINI_API_KEY"): TYPED_KEY})

    def test_no_test_reaches_a_real_keychain(self):
        import helpers

        self.assertIsInstance(helpers.keychain.BACKEND, MemoryKeychain)


class WorkerNoteTests(unittest.TestCase):
    def test_a_saved_key_that_cannot_be_read_is_named_in_the_workers_reason(self):
        store = temp_store_path()
        settings.write(Path(store), {"CHRONICLE_PROVIDER": "openai", "CHRONICLE_MODEL": "m",
                                     settings.KEYCHAIN: ["OPENAI_API_KEY"]})
        with mock.patch.object(keychain, "BACKEND", MemoryKeychain(fail=RuntimeError("locked"))):
            ctx = make_ctx(store)
        worker = Worker(ctx.store, ctx.config, FakeTransport(), poll_seconds=0.05)
        worker.start()
        status = worker.status()
        self.assertEqual(status["state"], "off")
        self.assertIn("no API key is configured (OPENAI_API_KEY); OPENAI_API_KEY was saved in the keychain, but the "
                      "keychain could not be read (RuntimeError: locked); jobs keep queuing", status["reason"])
        self.assertEqual(status["notes"], list(ctx.config.notes))


if __name__ == "__main__":
    unittest.main()
