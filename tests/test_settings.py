"""Settings saved with a command, the keys kept in the keychain, and the price settings.

Every store is a temporary folder, and the keychain is the in-memory stand-in tests/helpers.py puts in place:
no test reaches a real keychain, a real home folder or the network. Anything shaped like a key below is
assembled from parts.
"""

import io
import json
import logging
import os
import re
import stat
import sys
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

from parsica_chronicle import dedup, enrich, extras, keychain, settings
from parsica_chronicle.__main__ import main
from parsica_chronicle.config import ApiKey, ConfigError, load
from parsica_chronicle.llm import PRICES, KeyRing, Link, ModelChain, cost_usd, price
from parsica_chronicle.providers import PROVIDERS
from parsica_chronicle.store import Store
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
            "a keychain entry that is another variable of AWS's": {settings.KEYCHAIN: ["AWS_SECRET_ACCESS_KEY"]},
            "a value shaped like a key": {"CHRONICLE_MODEL": ANTHROPIC_SHAPED},
            "a provider remembered that is no provider": {settings.SAVED_FOR: "mystery"},
            "a provider remembered that is no word": {settings.SAVED_FOR: ["openai"]},
            "a provider remembered as none": {settings.SAVED_FOR: "none"},
        }
        for case, data in refused.items():
            with self.subTest(case=case), self.assertRaises(settings.SettingsError) as caught:
                settings.write(self.store, data)
            self.assertNotIn(ANTHROPIC_SHAPED, str(caught.exception))
        self.assertFalse((self.store / "settings.json").exists())

    def test_the_keychain_list_takes_each_providers_own_name_for_its_key(self):
        """Most providers' key variables end in _API_KEY, and the list took only names that do. Amazon Bedrock's is
        AWS's own name, AWS_BEARER_TOKEN_BEDROCK, so a key saved for it could not be recorded."""
        names = sorted({spec.key_var for spec in PROVIDERS.values()})
        self.assertIn("AWS_BEARER_TOKEN_BEDROCK", names)
        settings.write(self.store, {settings.KEYCHAIN: names})
        read = settings.read(self.store)
        self.assertEqual((sorted(read), sorted(read[settings.KEYCHAIN])), ([settings.KEYCHAIN], names))

    def test_the_provider_the_saved_settings_were_saved_for(self):
        """The saved provider; while that is none, the one it was switched off from; and where no provider was ever
        saved, the one the environment names, since they were saved while that one ran."""
        hosted = {"CHRONICLE_PROVIDER": " Anthropic "}
        for env, saved, wanted in (
                ({}, {}, "none"),
                ({}, {"CHRONICLE_PROVIDER": "openai"}, "openai"),
                (hosted, {"CHRONICLE_PROVIDER": "OpenAI "}, "openai"),             # what is saved, not what runs
                ({}, {"CHRONICLE_PROVIDER": "none", settings.SAVED_FOR: "openai"}, "openai"),
                (hosted, {"CHRONICLE_PROVIDER": "none", settings.SAVED_FOR: "openai"}, "openai"),
                ({}, {"CHRONICLE_PROVIDER": "none"}, "none"),
                (hosted, {"CHRONICLE_PROVIDER": "none"}, "none"),                  # switched off before this was kept
                (hosted, {"CHRONICLE_MODEL": "m"}, "anthropic"),
                ({"CHRONICLE_PROVIDER": ""}, {"CHRONICLE_MODEL": "m"}, "none")):
            with self.subTest(env=env, saved=saved):
                self.assertEqual(settings.saved_for(env, saved), wanted)
        self.assertNotIn(settings.SAVED_FOR, settings.effective({}, {settings.SAVED_FOR: "openai"}))    # no setting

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

    def test_a_saved_none_is_the_one_saved_setting_that_wins(self):
        """The background work is paid calls, so off is off wherever it is said: a saved provider of none switches
        off the provider the environment names. Every other saved setting still gives way to the environment."""
        env = {"CHRONICLE_PROVIDER": "Anthropic", "CHRONICLE_MODEL": "env-model"}
        for kept in ("none", " None "):
            with self.subTest(kept=kept):
                saved = {"CHRONICLE_PROVIDER": kept, "CHRONICLE_MODEL": "saved-model"}
                self.assertEqual(settings.switched_off(env, saved), "Anthropic")      # as the environment writes it
                merged = settings.effective(env, saved)
                self.assertEqual((merged["CHRONICLE_PROVIDER"], merged["CHRONICLE_MODEL"]), ("none", "env-model"))
        for env, saved in (({"CHRONICLE_PROVIDER": "anthropic"}, {"CHRONICLE_PROVIDER": "openai"}),   # a saved name
                           ({"CHRONICLE_PROVIDER": "anthropic"}, {}),
                           ({"CHRONICLE_PROVIDER": "none"}, {"CHRONICLE_PROVIDER": "none"}),          # nothing to win over
                           ({"CHRONICLE_PROVIDER": " "}, {"CHRONICLE_PROVIDER": "none"}),
                           ({}, {"CHRONICLE_PROVIDER": "none"})):
            with self.subTest(env=env, saved=saved):
                self.assertIsNone(settings.switched_off(env, saved))
        merged = settings.effective({"CHRONICLE_PROVIDER": "anthropic"}, {"CHRONICLE_PROVIDER": "openai"})
        self.assertEqual(merged["CHRONICLE_PROVIDER"], "anthropic")                 # the environment wins, as before


# What the release before this one, 1.0.0b1, takes in settings.json: its own list, written out here. That version
# stops on any other name there. So this is all this version may write to that file, or going back one version
# would take a hand step. A setting added later that an older version must not ignore joins this list on purpose.
LAST_RELEASE_TAKES = {
    "CHRONICLE_PROVIDER", "CHRONICLE_MODEL", "CHRONICLE_FALLBACK_MODELS", "CHRONICLE_EFFORT", "CHRONICLE_BASE_URL",
    "CHRONICLE_PRICE_IN", "CHRONICLE_PRICE_OUT", "CHRONICLE_CONVERSATION_COPIES", "CHRONICLE_ANTHROPIC_BASE_URL",
    "CHRONICLE_AZURE_BASE_URL", "CHRONICLE_BEDROCK_BASE_URL", "CHRONICLE_BEDROCK_MANTLE_BASE_URL",
    "CHRONICLE_CUSTOM_BASE_URL", "CHRONICLE_GOOGLE_BASE_URL", "CHRONICLE_GROQ_BASE_URL", "CHRONICLE_OLLAMA_BASE_URL",
    "CHRONICLE_OPENAI_BASE_URL", "CHRONICLE_OPENROUTER_BASE_URL", "keychain", "local",
}
LAST_RELEASE_KEY_NAME = r"[A-Z][A-Z0-9_]{0,60}_API_KEY"     # and the only names it takes in the keychain list
# Every setting this version takes from the environment: the names from before the rule that a new setting says
# whether it is safe to skip. A name added to config.SETTINGS after these has to follow the rule (the test below).
FROM_BEFORE_THE_RULE = LAST_RELEASE_TAKES - {"keychain", "local"} | {
    "CHRONICLE_STORE_PATH", "CHRONICLE_TOKENS", "CHRONICLE_HOST", "CHRONICLE_RUN_AS", "CHRONICLE_OAUTH_IDLE_DAYS",
    "CHRONICLE_API_KEY", "CHRONICLE_BACKUPS", "CHRONICLE_COPY_BEFORE_UPDATE", "CHRONICLE_RECORD_CAP",
    "CHRONICLE_REQUIRE_REFS_ON_VERIFIED", "CHRONICLE_TIMEZONE", "CHRONICLE_STRETCH_CHARS",
    "CHRONICLE_WORKER_CONCURRENCY", "CHRONICLE_PLUGIN_VERSION", "CHRONICLE_INGEST_CAP",
}
ROOT = Path(__file__).resolve().parent.parent


class SkipOrUnderstandTests(unittest.TestCase):
    """Every setting is one of two kinds. One that must be understood stops a version that does not know it, in
    settings.json and, by its name, in the environment. One that is safe to skip is skipped by a version that does
    not know it, which says so in its log, in settings-optional.json and in the environment. So an update that
    brings a setting never stops the version before it over something it could have run without."""

    def setUp(self):
        self.store = Path(temp_store_path())
        self.main = self.store / "settings.json"
        self.beside = self.store / "settings-optional.json"

    def env(self, **extra):
        return {"CHRONICLE_STORE_PATH": str(self.store), "CHRONICLE_TOKENS": TOKEN, **extra}

    def on_disk(self, where):
        return json.loads(where.read_text(encoding="utf-8"))

    def test_settings_json_is_written_with_only_what_the_last_release_takes(self):
        self.assertEqual(set(settings.MUST_UNDERSTAND), LAST_RELEASE_TAKES)
        keys = sorted({spec.key_var for spec in PROVIDERS.values()})
        everything = {name: "x" for name in settings.NAMES}
        everything.update({settings.KEYCHAIN: keys, settings.SAVED_FOR: "openai", "local": {"port": 8787}})
        self.assertEqual(settings.write(self.store, everything), self.main)
        main, beside = self.on_disk(self.main), self.on_disk(self.beside)
        self.assertLessEqual(set(main), LAST_RELEASE_TAKES)
        for name in main["keychain"]:
            self.assertRegex(name, f"^{LAST_RELEASE_KEY_NAME}$")
        self.assertEqual(beside, {"saved_for": "openai", "saved_with": settings._mark(main),
                                  "keychain": ["AWS_BEARER_TOKEN_BEDROCK"]})
        self.assertRegex(beside["saved_with"], "^[0-9a-f]{32}$")    # a mark of the settings, and none of them
        read = settings.read(self.store)                            # and the two read back as the one they were
        self.assertEqual({**read, "keychain": sorted(read["keychain"])}, everything)
        self.assertTrue(owner_only(self.main) and owner_only(self.beside))
        self.assertTrue(self.beside.read_text(encoding="utf-8").endswith("}\n"))

    def test_a_file_an_earlier_build_wrote_whole_into_settings_json_is_still_read_and_then_moved(self):
        self.main.write_text(json.dumps({"CHRONICLE_PROVIDER": "none", "saved_for": "openai",
                                         "keychain": ["AWS_BEARER_TOKEN_BEDROCK", "OPENAI_API_KEY"]}), encoding="utf-8")
        read = settings.read(self.store)
        self.assertEqual((read["saved_for"], sorted(read["keychain"])),
                         ("openai", ["AWS_BEARER_TOKEN_BEDROCK", "OPENAI_API_KEY"]))
        settings.write(self.store, read)                            # the next thing saved moves them
        self.assertEqual(self.on_disk(self.main), {"CHRONICLE_PROVIDER": "none", "keychain": ["OPENAI_API_KEY"]})
        self.assertEqual(self.on_disk(self.beside), {"saved_for": "openai", "keychain": ["AWS_BEARER_TOKEN_BEDROCK"],
                                                     "saved_with": settings._mark({"CHRONICLE_PROVIDER": "none"})})
        again = settings.read(self.store)                           # and they read back as they were
        self.assertEqual({**again, "keychain": sorted(again["keychain"])}, {**read, "keychain": sorted(read["keychain"])})

    def test_a_name_settings_json_does_not_know_stops_and_says_to_update(self):
        self.main.write_text(json.dumps({"CHRONICLE_MUST_SOMETHING": "on"}), encoding="utf-8")
        one = (f"{self.main}: CHRONICLE_MUST_SOMETHING is a setting from a newer version that this version must not "
               "ignore. Update Chronicle, or take it out.")
        with self.assertRaises(settings.SettingsError) as caught:
            settings.read(self.store)
        self.assertEqual(str(caught.exception), one)
        with self.assertRaises(ConfigError) as caught:
            load(self.env())
        self.assertEqual(str(caught.exception), one)
        self.main.write_text(json.dumps({"b_new": "1", "a_new": "2", "CHRONICLE_MODEL": "m"}), encoding="utf-8")
        with self.assertRaises(settings.SettingsError) as caught:
            settings.read(self.store)
        self.assertEqual(str(caught.exception), f"{self.main}: a_new, b_new are settings from a newer version that "
                                                "this version must not ignore. Update Chronicle, or take them out.")

    def test_a_name_the_optional_file_does_not_know_is_skipped_said_and_kept(self):
        later = {"something_new": {"a": [1, "two"]}, "another": "x", "saved_for": "openai",
                 "saved_with": settings._mark({})}
        self.beside.write_text(json.dumps(later), encoding="utf-8")
        saved, skipped = settings.read_all(self.store)
        self.assertEqual(saved, {"saved_for": "openai"})
        self.assertEqual(skipped, (f"something_new in {self.beside} is not a setting this version knows, so it is "
                                   f"skipped.", f"another in {self.beside} is not a setting this version knows, so it "
                                   "is skipped."))
        config = load(self.env())                                   # it starts, and carries what it has to say
        self.assertEqual(config.skipped, skipped)
        settings.write(self.store, {"CHRONICLE_MODEL": "m"})        # a write by this version, with no note to keep
        self.assertEqual(self.on_disk(self.beside), {"something_new": {"a": [1, "two"]}, "another": "x"})
        self.assertEqual(self.on_disk(self.main), {"CHRONICLE_MODEL": "m"})
        settings.write(self.store, {"CHRONICLE_MODEL": "m", "saved_for": "google"})
        self.assertEqual(self.on_disk(self.beside), {**later, "saved_for": "google",
                                                     "saved_with": settings._mark({"CHRONICLE_MODEL": "m"})})

    def test_the_note_of_the_provider_counts_only_while_settings_json_holds_what_it_was_saved_with(self):
        """The last release does not look at settings-optional.json, and writes settings.json under it. Switched off
        for OpenAI by this version, then given another provider's model by the last release and switched off again,
        the folder came back with a note that said the model was saved for OpenAI, and chronicle provider openai
        kept it. The note carries a mark of the settings it was saved with, and counts only while they stand."""
        mine = {"CHRONICLE_PROVIDER": "none", "CHRONICLE_MODEL": "gpt-x", "saved_for": "openai"}
        settings.write(self.store, mine)
        self.assertEqual(settings.read_all(self.store), (mine, ()))
        copies = {"CHRONICLE_PROVIDER": "none", "CHRONICLE_MODEL": "gpt-x", "CHRONICLE_CONVERSATION_COPIES": "off"}
        self.main.write_text(json.dumps(copies), encoding="utf-8")  # the last release, on what the note is not about
        self.assertEqual(settings.read_all(self.store), ({**copies, "saved_for": "openai"}, ()))
        theirs = {"CHRONICLE_PROVIDER": "none", "CHRONICLE_MODEL": "claude-y"}
        self.main.write_text(json.dumps(theirs), encoding="utf-8")  # and on what it is about
        gone = (f"saved_for in {self.beside} was saved with other settings than {self.main} holds now, so it is "
                "skipped.",)
        self.assertEqual(settings.read_all(self.store), (theirs, gone))
        self.assertEqual(load(self.env()).skipped, gone)            # said as the service starts
        self.assertEqual(settings.saved_for({}, settings.read(self.store)), "none")
        settings.write(self.store, settings.read(self.store))       # and the next thing saved takes it away
        self.assertEqual((self.on_disk(self.main), self.beside.exists()), (theirs, False))
        for mark in ({}, {"saved_with": "0" * 32}, {"saved_with": 7}):    # a note with no mark, or another's
            self.beside.write_text(json.dumps({"saved_for": "openai", **mark}), encoding="utf-8")
            self.assertNotIn("saved_for", settings.read(self.store))
        self.beside.write_text(json.dumps({"saved_with": settings._mark(theirs)}), encoding="utf-8")
        self.assertEqual(settings.read_all(self.store), (theirs, ()))    # a mark with no note says nothing

    def test_a_name_shaped_like_a_key_stops_the_start_in_either_file_and_is_never_written_out(self):
        said = ("a name in it holds what looks like an Anthropic API key. A key belongs in the keychain or the "
                "environment, never in this file")
        for where, value in ((self.main, "x"), (self.beside, True), (self.beside, {"a": 1})):
            with self.subTest(where=where.name, value=value):
                where.write_text(json.dumps({ANTHROPIC_SHAPED: value}), encoding="utf-8")
                with self.assertRaises(settings.SettingsError) as caught:
                    settings.read_all(self.store)
                self.assertEqual(str(caught.exception), f"{where}: {said}")
                with self.assertNoLogs(level="DEBUG"), self.assertRaises(ConfigError) as caught:
                    load(self.env())
                self.assertEqual(str(caught.exception), f"{where}: {said}")
                where.unlink()

    def test_a_value_there_that_this_version_cannot_use_is_skipped_too(self):
        self.beside.write_text(json.dumps({"saved_for": "a-provider-from-later", "keychain": "not a list"}),
                               encoding="utf-8")
        saved, skipped = settings.read_all(self.store)
        self.assertEqual(saved, {})
        self.assertEqual(skipped, (f"saved_for in {self.beside} holds a value this version cannot use, so it is "
                                   f"skipped.", f"keychain in {self.beside} holds a value this version cannot use, so "
                                   "it is skipped."))
        self.beside.write_text(json.dumps({"keychain": ["A_KEY_NAME_FROM_LATER", "AWS_BEARER_TOKEN_BEDROCK"]}),
                               encoding="utf-8")
        self.assertEqual(settings.read_all(self.store),
                         ({"keychain": ["A_KEY_NAME_FROM_LATER", "AWS_BEARER_TOKEN_BEDROCK"]}, ()))
        self.assertEqual(load(self.env()).skipped, ())              # a key's name nobody asks for harms nothing

    def test_a_value_shaped_like_a_key_stops_the_start_in_the_optional_file_under_any_name(self):
        for case, data in {"a name it does not know": {"something_new": ANTHROPIC_SHAPED},
                           "deep inside one": {"something_new": {"a": [{"b": ANTHROPIC_SHAPED}]}},
                           "as a name": {"something_new": {ANTHROPIC_SHAPED: 1}},
                           "as a name of its own": {ANTHROPIC_SHAPED: True},
                           "a name it knows": {"saved_for": ANTHROPIC_SHAPED}}.items():
            with self.subTest(case=case):
                self.beside.write_text(json.dumps(data), encoding="utf-8")
                with self.assertRaises(settings.SettingsError) as caught:
                    settings.read(self.store)
                self.assertIn("holds what looks like an Anthropic API key. A key belongs in the keychain or the "
                              "environment, never in this file", str(caught.exception))
                self.assertNotIn(ANTHROPIC_SHAPED, str(caught.exception))
                with self.assertRaises(ConfigError):
                    load(self.env())
                with self.assertRaises(settings.SettingsError):     # and nothing is saved over it
                    settings.write(self.store, {"CHRONICLE_MODEL": "m"})
                self.assertFalse(self.main.exists())

    def test_an_optional_file_that_is_no_object_of_settings_stops_the_start(self):
        for text, said in (("not json", "is not valid JSON; fix it, or delete it to start again"),
                           ("[]", "is not a JSON object of settings"), ('"x"', "is not a JSON object of settings")):
            with self.subTest(text=text):
                self.beside.write_text(text, encoding="utf-8")
                with self.assertRaises(ConfigError) as caught:
                    load(self.env())
                self.assertEqual(str(caught.exception), f"{self.beside} {said}")

    def test_a_name_in_the_environment_this_version_does_not_know_is_skipped_and_said(self):
        config = load(self.env(CHRONICLE_SOMETHING_NEW="1", CHRONICLE_ANOTHER="", SOMETHING_ELSE="x",
                               chronicle_lower="x"))
        self.assertEqual(config.skipped, ("CHRONICLE_ANOTHER is not a setting this version knows, so it is skipped.",
                                          "CHRONICLE_SOMETHING_NEW is not a setting this version knows, so it is "
                                          "skipped."))
        self.assertEqual(load(self.env(CHRONICLE_TIMEZONE="UTC", CHRONICLE_OPENAI_BASE_URL="")).skipped, ())

    def test_a_name_that_says_it_must_be_understood_stops_a_version_that_does_not_know_it(self):
        for need_tokens in (True, False):                           # the service, and a command
            with self.subTest(need_tokens=need_tokens), self.assertRaises(ConfigError) as caught:
                load(self.env(CHRONICLE_MUST_SOMETHING_NEW="1", CHRONICLE_SOMETHING_NEW="1"), need_tokens=need_tokens)
            self.assertEqual(str(caught.exception),
                             "CHRONICLE_MUST_SOMETHING_NEW must be understood, and this version does not know it, so "
                             "the service does not start. Update Chronicle, or take it out of the environment.")

    def test_the_service_says_each_skipped_setting_in_its_log_as_it_starts(self):
        from starlette.testclient import TestClient

        from parsica_chronicle.app import create_app
        self.beside.write_text(json.dumps({"something_new": True}), encoding="utf-8")
        config = load(self.env(CHRONICLE_SOMETHING_NEW="1", CHRONICLE_HOST="chronicle.example.com"))
        with self.assertLogs("parsica_chronicle.app", level="WARNING") as logs, TestClient(create_app(config)):
            pass
        self.assertEqual([line.split(":", 2)[2] for line in logs.output],
                         ["settings: CHRONICLE_SOMETHING_NEW is not a setting this version knows, so it is skipped.",
                          f"settings: something_new in {self.beside} is not a setting this version knows, so it is "
                          "skipped."])
        with self.assertNoLogs("parsica_chronicle.app", level="WARNING"):
            with TestClient(create_app(load({"CHRONICLE_STORE_PATH": temp_store_path(), "CHRONICLE_TOKENS": TOKEN}))):
                pass

    def test_every_setting_the_program_reads_is_in_the_list_with_its_kind(self):
        from parsica_chronicle import config
        self.assertEqual((config.MUST, config.SKIP, config.MUST_PREFIX),
                         ("must be understood", "safe to skip", "CHRONICLE_MUST_"))
        files = [*(ROOT / "src" / "parsica_chronicle").rglob("*.py"), *(ROOT / "hooks").iterdir(),
                 *(ROOT / "skills" / "setup").iterdir(), ROOT / "Dockerfile", ROOT / "fly.toml", ROOT / "render.yaml"]
        named = set()
        for file in files:
            if file.is_file():
                named |= set(re.findall(r"CHRONICLE_[A-Z0-9_]*[A-Z0-9]", file.read_text(encoding="utf-8")))
        named -= {"CHRONICLE_LOCAL_TOKEN",                          # the keychain's name for an entry, and no setting
                  "CHRONICLE_MUST"}                                 # the prefix itself
        named |= {spec.base_url_var for spec in PROVIDERS.values()}
        self.assertEqual(named - set(config.SETTINGS), set())       # a name the program reads and the list lacks
        self.assertEqual(set(config.SETTINGS) - named, set())       # a name the list has and nothing reads
        self.assertLessEqual(set(config.SETTINGS.values()), {config.MUST, config.SKIP})
        for name in settings.NAMES:                                 # what settings.json holds must be understood
            self.assertEqual(config.SETTINGS[name], config.MUST, name)

    def test_a_setting_added_after_the_rule_is_safe_to_skip_or_carries_the_prefix(self):
        """The names from before the rule are written out above. A name the list gains after them is a new setting:
        safe to skip, or named so that a version from before it stops."""
        from parsica_chronicle import config
        self.assertLessEqual(FROM_BEFORE_THE_RULE, set(config.SETTINGS))             # none was taken away
        for name in set(config.SETTINGS) - FROM_BEFORE_THE_RULE:
            with self.subTest(name=name):
                self.assertTrue(config.SETTINGS[name] == config.SKIP or name.startswith(config.MUST_PREFIX))
        for name in FROM_BEFORE_THE_RULE:
            self.assertFalse(name.startswith(config.MUST_PREFIX))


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

    def test_a_saved_none_switches_off_the_provider_the_environment_names(self):
        self.save(CHRONICLE_PROVIDER="none")
        config = self.load(CHRONICLE_PROVIDER="anthropic", ANTHROPIC_API_KEY=KEY_A)
        self.assertEqual((config.provider, config.background, config.endpoints, config.api_keys),
                         ("none", False, (), ()))                           # no model is called, and no key is read

    def test_switching_off_never_stops_a_service_that_started(self):
        """What the environment set for the provider it names is still read by that provider's rules while a saved
        none switches it off. Read by the rules of no provider, an effort only OpenAI takes stopped the service."""
        env = {"CHRONICLE_PROVIDER": "openai", "CHRONICLE_EFFORT": "minimal", "OPENAI_API_KEY": KEY_A,
               "CHRONICLE_FALLBACK_MODELS": "other-model, anthropic=claude-one"}
        self.assertEqual(self.load(**env).effort, "minimal")                # it started before
        self.save(CHRONICLE_PROVIDER="none")
        config = self.load(**env)
        self.assertEqual((config.provider, config.background, config.effort), ("none", False, "minimal"))
        azure = {"CHRONICLE_PROVIDER": "azure", "CHRONICLE_MODEL": "my-deployment", "AZURE_OPENAI_API_KEY": KEY_A,
                 "CHRONICLE_BASE_URL": "https://example.openai.azure.com"}
        self.assertFalse(self.load(**azure).background)
        self.assertFalse(self.load(CHRONICLE_PROVIDER="not-a-provider").background)     # off is off, whatever it names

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

    def test_provider_none_switches_off_what_the_hosting_services_settings_name_and_says_so_loudly(self):
        """In the cloud the provider is set in the environment. chronicle provider none there used to save none, say
        in one indented line that the environment wins, end as a success, and leave the paid calls running. Now the
        saved none wins, and the command says loudly that the hosting settings still name a provider, and how to
        take it out there. It ends as a success, since the switch-off works."""
        hosted = {"CHRONICLE_PROVIDER": "anthropic", "ANTHROPIC_API_KEY": KEY_A}
        code, out, err = self.run("provider", "none", **hosted)
        self.assertEqual((code, err), (0, ""))
        self.assertEqual(self.run.saved(), {"CHRONICLE_PROVIDER": "none"})
        self.assertNotIn("the environment wins over a saved setting", out)
        said = out.splitlines()
        start = said.index("THE BACKGROUND WORK IS SWITCHED OFF, BUT THE HOSTING SERVICE'S SETTINGS STILL NAME A "
                           "PROVIDER.")
        self.assertEqual(said[start - 1], "")                               # set apart, after the usual lines
        self.assertEqual(said[start + 1:], [
            "The saved none wins over it. Off is off: from the service's next start, no model is called.",
            "Restart the service now, so that it reads the saved none. On your own computer: chronicle local stop, "
            "then chronicle local start. In a cloud account: restart the service from the hosting service's own "
            "page.",
            "CHRONICLE_PROVIDER is still set to anthropic in the environment, which is where the settings of a "
            "hosting service such as Fly.io or Render arrive.",
            "To take it out there too: at your hosting service, open the settings of the service Chronicle runs as, "
            "where its environment variables or secrets are kept, delete CHRONICLE_PROVIDER, and let the service "
            "restart. On a server of your own, take it out of the env file the service starts with.",
            "To switch the background work on again: chronicle provider NAME. While CHRONICLE_PROVIDER is set in "
            "the environment, the provider it names there is the one that runs, whichever is saved.",
        ])
        self.assertNotIn(KEY_A, out)
        self.assertFalse(load(env_for(self.run.store, **hosted), need_tokens=False).background)   # as the service reads it

    def test_in_a_fly_io_machine_the_loud_lines_give_fly_ios_own_restart(self):
        """Fly.io has no page with a restart on it, so the line there is Fly.io's own tool, with the app's name, as
        chronicle restore says it (backup.how_to_restart)."""
        hosted = {"CHRONICLE_PROVIDER": "anthropic", "ANTHROPIC_API_KEY": KEY_A, "FLY_APP_NAME": "chronicle-abcd"}
        code, out, _err = self.run("provider", "none", **hosted)
        self.assertEqual(code, 0)
        self.assertIn("Restart the service now, so that it reads the saved none. This is a Fly.io machine, so on "
                      "your own computer: fly apps restart chronicle-abcd\n", out)

    def test_what_says_why_it_is_off_stays_true_under_a_saved_none(self):
        """Each message that says the background work is off gave the reason as "CHRONICLE_PROVIDER is not set".
        Where a saved none switches off a provider the environment names, that variable is set, so there the
        reason is the saved none: on /health, where the worker says it, and from the commands."""
        hosted = {"CHRONICLE_PROVIDER": "anthropic", "ANTHROPIC_API_KEY": KEY_A}
        self.assertEqual(load(env_for(self.run.store), need_tokens=False).why_off, "CHRONICLE_PROVIDER is not set")
        self.run("provider", "none", **hosted)
        why = "switched off with chronicle provider none, which wins over the CHRONICLE_PROVIDER the environment sets"
        config = load(env_for(self.run.store, **hosted), need_tokens=False)
        self.assertEqual((config.switched_off, config.why_off), ("anthropic", why))
        saved_alone = load(env_for(self.run.store), need_tokens=False)          # no environment names a provider
        self.assertEqual((saved_alone.switched_off, saved_alone.why_off), ("", "CHRONICLE_PROVIDER is not set"))
        worker = Worker(Store(config.db_path), config)
        worker.start()
        self.assertEqual(worker.status()["reason"],
                         f"the background work is off ({why}); nothing is queued and no model is called")
        code, _out, err = self.run("enrich", "--check", **hosted)
        self.assertEqual(code, 2)
        self.assertIn(f"chronicle: the background work is off ({why}), so no model is called and nothing is queued. "
                      "To use this command, switch it on again: chronicle provider NAME (anthropic, ", err)
        self.assertIn("The provider the environment names is then the one that runs.\n", err)
        self.assertNotIn("set CHRONICLE_PROVIDER to", err)                       # it is set
        self.assertEqual(dedup.background_off(why), f"the background work is off ({why}): the sample was not labeled")
        self.assertEqual(dedup.background_off(), dedup.BACKGROUND_OFF)

    def test_no_message_gives_that_reason_in_words_of_its_own(self):
        """The reason is said in one place (config.NOT_SET, Config.why_off). A message that wrote it out again
        would say the variable is not set where a saved none switches off one that is."""
        source = Path(settings.__file__).parent
        found = {path.name: path.read_text(encoding="utf-8").count("CHRONICLE_PROVIDER is not set")
                 for path in sorted(source.glob("*.py"))}
        self.assertEqual({name: count for name, count in found.items() if count}, {"config.py": 1, "dedup.py": 1})

    def test_the_commands_that_show_the_settings_say_a_saved_none_wins(self):
        hosted = {"CHRONICLE_PROVIDER": "anthropic", "ANTHROPIC_API_KEY": KEY_A}
        self.run("provider", "none", **hosted)
        wins = ("The saved none wins: the background work is off, and no model is called. CHRONICLE_PROVIDER is still "
                "set to anthropic in the environment, which is where the settings of a hosting service such as "
                "Fly.io or Render arrive.\n")
        code, out, _err = self.run("provider", **hosted)
        self.assertEqual(code, 0)
        self.assertIn("provider: none (saved, and it wins over the environment)\n", out)
        self.assertIn(wins, out)
        self.assertIn("To take it out there too: at your hosting service", out)
        self.assertNotIn("THE BACKGROUND WORK IS SWITCHED OFF", out)         # loud once, from the command that did it
        code, out, _err = self.run("settings", **hosted)
        self.assertEqual(code, 0)
        self.assertIn("The environment wins over a saved setting, but for a saved provider of none.\n", out)
        self.assertRegex(out, r"  provider   none +saved, and it wins over the environment\n")
        self.assertIn("keys       none read: the background work is off", out)
        self.assertIn("The background work is off: no model is called. chronicle provider NAME switches it on.\n"
                      + wins, out)
        self.assertNotIn(KEY_A, out)

    def test_a_provider_named_again_switches_it_on_and_the_environment_names_which(self):
        hosted = {"CHRONICLE_PROVIDER": "anthropic", "ANTHROPIC_API_KEY": KEY_A}
        self.run("provider", "none", **hosted)
        code, out, _err = self.run("provider", "openai", **hosted)
        self.assertEqual(code, 0)
        self.assertIn("Saved CHRONICLE_PROVIDER: openai\n  CHRONICLE_PROVIDER is also set in the environment, and the "
                      "environment wins over a saved setting.\n", out)
        self.assertNotIn("STILL NAME A PROVIDER", out)
        self.assertEqual(load(env_for(self.run.store, **hosted), need_tokens=False).provider, "anthropic")
        self.assertEqual(self.run("provider", **hosted)[1].splitlines()[0], "provider: anthropic (from the environment)")

    def test_nothing_is_said_loudly_where_no_environment_names_a_provider(self):
        self.run("provider", "openai")
        for env in ({}, {"CHRONICLE_PROVIDER": "none"}, {"CHRONICLE_PROVIDER": ""}):
            with self.subTest(env=env):
                code, out, _err = self.run("provider", "none", **env)
                self.assertEqual(code, 0)
                self.assertNotIn("STILL NAME A PROVIDER", out)
                self.assertNotIn("hosting service", out)
                self.assertNotIn("hosting service", self.run("settings", **env)[1])
        # another setting saved while the saved none is winning: said by show, not shouted again
        hosted = {"CHRONICLE_PROVIDER": "anthropic"}
        self.assertNotIn("STILL NAME A PROVIDER", self.run("model", "some-model", **hosted)[1])

    def test_what_the_environment_names_is_shown_only_when_it_is_a_provider(self):
        code, out, _err = self.run("provider", "none", CHRONICLE_PROVIDER="not\x1b[31m-a-provider")
        self.assertEqual(code, 0)
        self.assertIn("CHRONICLE_PROVIDER is still set in the environment, which is where", out)
        self.assertNotIn("\x1b", out)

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

    def test_switching_off_and_on_again_to_the_same_provider_keeps_everything_saved_for_it(self):
        """chronicle provider NAME cleared what was saved whenever NAME was not the saved provider, and after
        chronicle provider none the saved provider is none. So someone who had turned the fallbacks off got the
        paid defaults back by switching off and on, even to the same provider."""
        self.run("provider", "openai", "--model", "m")
        self.run("fallbacks", "none")
        self.run("effort", "high")
        self.run("price", "1", "2")
        before = self.run.saved()
        code, out, _err = self.run("provider", "none")
        self.assertEqual(code, 0)
        self.assertNotIn("saved_for", out)
        self.assertEqual(self.run.saved(), {**before, "CHRONICLE_PROVIDER": "none", "saved_for": "openai"})
        on_disk = json.loads((self.run.store / "settings.json").read_text(encoding="utf-8"))
        self.assertEqual(on_disk, {**before, "CHRONICLE_PROVIDER": "none"})         # the note is not in this file,
        beside = json.loads((self.run.store / "settings-optional.json").read_text(encoding="utf-8"))
        self.assertEqual(beside, {"saved_for": "openai", "saved_with": settings._mark(on_disk)})    # but beside it
        self.assertEqual(self.run("provider", "none")[0], 0)                # said twice, still remembered
        self.assertEqual(self.run.saved()["saved_for"], "openai")
        self.assertEqual(self.run("effort", "low")[0], 0)                   # a setting changed while it is off
        code, out, err = self.run("provider", "openai")
        self.assertEqual((code, err), (0, ""))
        self.assertEqual(self.run.saved(), {**before, "CHRONICLE_EFFORT": "low"})
        self.assertNotIn("Cleared", out)
        self.assertIn("Saved CHRONICLE_PROVIDER: openai\nKept what was saved for openai: CHRONICLE_MODEL, "
                      "CHRONICLE_FALLBACK_MODELS, CHRONICLE_EFFORT, CHRONICLE_PRICE_IN, CHRONICLE_PRICE_OUT.\n"
                      "Settings file: ", out)
        config = load(env_for(self.run.store, OPENAI_API_KEY=KEY_A), need_tokens=False)
        self.assertEqual((config.model, config.fallback_models, config.effort), ("m", (), "low"))
        out = self.run("provider", "openai")[1]                             # named again while it is on: nothing to say
        self.assertNotIn("Kept", out)
        self.assertEqual(self.run.saved(), {**before, "CHRONICLE_EFFORT": "low"})

    def test_what_the_same_command_saves_is_not_called_kept(self):
        self.run("provider", "openai", "--model", "m1")
        self.run("fallbacks", "none")
        self.run("provider", "none")
        code, out, _err = self.run("provider", "openai", "--model", "m2")
        self.assertEqual(code, 0)
        self.assertIn("Saved CHRONICLE_MODEL: m2\nKept what was saved for openai: CHRONICLE_FALLBACK_MODELS.\n", out)
        self.assertEqual(self.run.saved(), {"CHRONICLE_PROVIDER": "openai", "CHRONICLE_MODEL": "m2",
                                            "CHRONICLE_FALLBACK_MODELS": "none"})
        settings.write(self.run.store, {"CHRONICLE_PROVIDER": "none", "saved_for": "openai", "CHRONICLE_MODEL": "m1"})
        out = self.run("provider", "openai", "--model", "m2")[1]            # and with nothing else kept, no line
        self.assertNotIn("Kept", out)

    def test_a_model_the_last_release_saved_for_another_provider_is_not_kept_for_the_one_the_note_names(self):
        self.run("provider", "openai", "--model", "gpt-x")
        self.run("provider", "none")                                        # this version: remembered for openai
        self.assertEqual(self.run.saved()["saved_for"], "openai")
        main = self.run.store / "settings.json"                             # the last release, which writes this file
        main.write_text(json.dumps({"CHRONICLE_PROVIDER": "none", "CHRONICLE_MODEL": "claude-y"}), encoding="utf-8")
        self.assertNotIn("saved_for", self.run.saved())                     # alone: anthropic, a model, and off again
        code, out, _err = self.run("provider", "openai", "--model", "gpt-z")
        self.assertEqual(code, 0)
        self.assertNotIn("Kept", out)
        self.assertEqual(self.run.saved(), {"CHRONICLE_PROVIDER": "openai", "CHRONICLE_MODEL": "gpt-z"})
        self.assertFalse((self.run.store / "settings-optional.json").exists())

    def test_the_provider_is_remembered_only_where_something_is_saved_for_it(self):
        """The note is written only where it has a use, and it goes when the provider is named again, and its file
        with it when the file holds nothing else."""
        self.run("provider", "anthropic")
        self.assertEqual(self.run("provider", "none")[0], 0)
        self.assertEqual(self.run.saved(), {"CHRONICLE_PROVIDER": "none"})  # nothing saved for it: nothing to find
        self.run("provider", "openai", "--model", "m")
        self.run("provider", "none")
        self.assertEqual(self.run.saved()["saved_for"], "openai")
        self.assertTrue((self.run.store / "settings-optional.json").is_file())
        self.run("provider", "openai")
        self.assertNotIn("saved_for", self.run.saved())                     # on again: the note has done its work
        self.assertFalse((self.run.store / "settings-optional.json").exists())
        self.run("provider", "none")
        self.assertEqual(self.run.saved()["saved_for"], "openai")
        self.run("model", "--clear")
        self.assertEqual(self.run.saved(), {"CHRONICLE_PROVIDER": "none", "saved_for": "openai"})
        self.assertEqual(self.run("provider", "none")[0], 0)                # nothing is left that it was saved for
        self.assertEqual(self.run.saved(), {"CHRONICLE_PROVIDER": "none"})
        self.assertEqual(self.run("provider", "none", "--model", "m")[0], 0)        # a model given with the none
        self.assertEqual(self.run.saved(), {"CHRONICLE_PROVIDER": "none", "CHRONICLE_MODEL": "m"})

    def test_fallbacks_none_survives_a_change_to_another_provider(self):
        """It names no model, so it holds whatever the provider is. A real change of provider still clears the
        model names and the rest, which belong to the provider before."""
        self.run("provider", "openai", "--model", "m")
        self.run("fallbacks", "none")
        self.run("effort", "high")
        code, out, err = self.run("provider", "anthropic")
        self.assertEqual((code, err), (0, ""))
        self.assertIn("Cleared CHRONICLE_MODEL\nCleared CHRONICLE_EFFORT\n"
                      "Kept CHRONICLE_FALLBACK_MODELS: none. It names no model, so it holds for anthropic too: no "
                      "fallback model is tried.\nSettings file: ", out)
        self.assertNotIn("Cleared CHRONICLE_FALLBACK_MODELS", out)
        self.assertEqual(self.run.saved(), {"CHRONICLE_PROVIDER": "anthropic", "CHRONICLE_FALLBACK_MODELS": "none"})
        config = load(env_for(self.run.store, ANTHROPIC_API_KEY=KEY_A), need_tokens=False)
        self.assertEqual((config.model, config.fallback_models), (PROVIDERS["anthropic"].model, ()))
        self.run("provider", "none")                                        # by way of none, to another one
        self.assertEqual(self.run.saved()["saved_for"], "anthropic")
        code, out, _err = self.run("provider", "openai")
        self.assertEqual(code, 0)
        self.assertEqual(self.run.saved(), {"CHRONICLE_PROVIDER": "openai", "CHRONICLE_FALLBACK_MODELS": "none"})
        self.run("fallbacks", "one-model", "google=another")                # a list that names models is the provider's
        out = self.run("provider", "anthropic")[1]
        self.assertIn("Cleared CHRONICLE_FALLBACK_MODELS\n", out)
        self.assertNotIn("Kept", out)
        self.assertEqual(self.run.saved(), {"CHRONICLE_PROVIDER": "anthropic"})

    def test_the_provider_a_hosting_service_names_is_the_one_its_saved_settings_were_saved_for(self):
        """In the cloud the provider is in the environment and none is saved. What is saved there was saved while
        that provider ran, so switching it off and on again keeps it, and so does naming it for the first time."""
        hosted = {"CHRONICLE_PROVIDER": "anthropic", "ANTHROPIC_API_KEY": KEY_A}
        self.run("fallbacks", "none", **hosted)
        self.run("model", "claude-sonnet-5", **hosted)
        kept = {"CHRONICLE_FALLBACK_MODELS": "none", "CHRONICLE_MODEL": "claude-sonnet-5"}
        self.run("provider", "none", **hosted)
        self.assertEqual(self.run.saved(), {**kept, "CHRONICLE_PROVIDER": "none", "saved_for": "anthropic"})
        code, out, _err = self.run("provider", "anthropic", **hosted)
        self.assertEqual(code, 0)
        self.assertNotIn("Cleared", out)
        self.assertIn("Kept what was saved for anthropic: CHRONICLE_MODEL, CHRONICLE_FALLBACK_MODELS.\n", out)
        self.assertEqual(self.run.saved(), {**kept, "CHRONICLE_PROVIDER": "anthropic"})
        settings.write(self.run.store, kept)                                # no provider ever saved
        out = self.run("provider", "anthropic", **hosted)[1]
        self.assertNotIn("Cleared", out)
        self.assertEqual(self.run.saved(), {**kept, "CHRONICLE_PROVIDER": "anthropic"})
        settings.write(self.run.store, kept)
        out = self.run("provider", "openai", **hosted)[1]                   # another one: a real change
        self.assertIn("Cleared CHRONICLE_MODEL\n", out)
        self.assertEqual(self.run.saved(), {"CHRONICLE_FALLBACK_MODELS": "none", "CHRONICLE_PROVIDER": "openai"})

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

    def test_a_bedrock_key_is_saved_and_read_like_any_other(self):
        """chronicle key bedrock put the key in the keychain, could not record its name in the settings file, which
        took only names that end in _API_KEY, and said nothing was saved. Now the file takes Amazon Bedrock's name
        for its key, and a saved Bedrock key is read as the others are."""
        self.run("provider", "bedrock", "--model", "us.anthropic.claude-haiku-5-5")
        self.assertIn("Amazon Bedrock (AWS_BEARER_TOKEN_BEDROCK): not set, so AWS's own credentials are used",
                      self.run("settings")[1])
        code, out, err = self.run("key", tty=True, typed=TYPED_KEY)
        self.assertEqual((code, err), (0, ""))
        self.assertIn("Saved the key for Amazon Bedrock in this computer's keychain, as AWS_BEARER_TOKEN_BEDROCK.", out)
        self.assertNotIn(TYPED_KEY, out)
        self.assertEqual(self.keychain.saved, {(keychain.SERVICE, "AWS_BEARER_TOKEN_BEDROCK"): TYPED_KEY})
        self.assertEqual(self.run.saved()[settings.KEYCHAIN], ["AWS_BEARER_TOKEN_BEDROCK"])
        self.assertIn("Amazon Bedrock (AWS_BEARER_TOKEN_BEDROCK): saved in the keychain", self.run("settings")[1])

        def keys(**env):
            config = load(env_for(self.run.store, **env), need_tokens=False)
            return [(key.label, key.value) for key in config.api_keys]

        self.assertEqual(keys(), [("keychain", TYPED_KEY)])
        self.assertEqual(keys(AWS_BEARER_TOKEN_BEDROCK=KEY_A), [("default", KEY_A)])     # the environment wins
        self.run("provider", "bedrock-mantle", "--model", "anthropic.claude-haiku-5-5")
        self.assertEqual(keys(), [("keychain", TYPED_KEY)])                 # one name, so one key serves both
        self.assertEqual(self.run("key", "bedrock", tty=True, typed=TYPED_KEY + "2")[0], 0)      # typed again
        self.assertEqual(self.run.saved()[settings.KEYCHAIN], ["AWS_BEARER_TOKEN_BEDROCK"])
        self.assertEqual(keys(), [("keychain", TYPED_KEY + "2")])
        code, out, _err = self.run("key", "--remove")
        self.assertEqual((code, out), (0, "Removed the key for Amazon Bedrock, Messages API from the keychain.\n"))
        self.assertEqual((self.keychain.saved, self.run.saved().get(settings.KEYCHAIN)), ({}, None))
        self.assertEqual(keys(), [("aws", "not-needed")])                   # AWS's own credentials again

    def test_a_key_the_settings_file_cannot_record_is_not_called_unsaved(self):
        self.run("provider", "openai", "--model", "m")
        with mock.patch.object(settings, "write", side_effect=settings.SettingsError("the file cannot be written")):
            code, out, err = self.run("key", tty=True, typed=TYPED_KEY)
        self.assertEqual((code, out), (2, ""))
        self.assertEqual(err, "chronicle: the key is in this computer's keychain, as OPENAI_API_KEY, but the settings "
                              "file could not record that it is there, so the service will not read it: the file "
                              "cannot be written. To take it out again: chronicle key openai --remove\n")
        self.assertEqual(self.keychain.saved, {(keychain.SERVICE, "OPENAI_API_KEY"): TYPED_KEY})
        self.assertNotIn(TYPED_KEY, err)

    def test_a_settings_file_that_cannot_be_written_is_said_and_never_a_traceback(self):
        """A folder that cannot be written to, a full disk, a file another program holds: the write raises OSError,
        which no command caught. chronicle key had put the key in the keychain by then, and ended in a traceback."""
        self.run("provider", "openai", "--model", "m")
        where = settings.path(self.run.store)
        full = mock.patch("parsica_chronicle.private.replace", side_effect=PermissionError(13, "Permission denied"))
        with full:
            code, out, err = self.run("key", tty=True, typed=TYPED_KEY)
        self.assertEqual((code, out), (2, ""))
        self.assertEqual(err, "chronicle: the key is in this computer's keychain, as OPENAI_API_KEY, but the settings "
                              "file could not record that it is there, so the service will not read it: "
                              f"{where} cannot be written: PermissionError. To take it out again: "
                              "chronicle key openai --remove\n")
        self.assertEqual(self.keychain.saved, {(keychain.SERVICE, "OPENAI_API_KEY"): TYPED_KEY})
        with full:                              # taking it out again needs no write: the file never listed it
            self.assertEqual(self.run("key", "--remove")[0], 0)
        self.assertEqual(self.keychain.saved, {})

        self.assertEqual(self.run("key", tty=True, typed=TYPED_KEY)[0], 0)
        with full:                              # typed again: the file lists it already, and is left alone
            code, out, err = self.run("key", tty=True, typed=TYPED_KEY + "2")
        self.assertEqual((code, err), (0, ""))
        self.assertIn("Saved the key for OpenAI in this computer's keychain, as OPENAI_API_KEY.", out)
        self.assertEqual(self.keychain.saved, {(keychain.SERVICE, "OPENAI_API_KEY"): TYPED_KEY + "2"})
        self.assertEqual(self.run.saved()[settings.KEYCHAIN], ["OPENAI_API_KEY"])

        with full:                              # taken out of the keychain, and the file still lists it
            code, out, err = self.run("key", "--remove")
        self.assertEqual((code, out), (2, ""))
        self.assertEqual(err, "chronicle: the key for OpenAI is out of this computer's keychain, but the settings file "
                              f"still lists OPENAI_API_KEY as saved there: {where} cannot be written: PermissionError. "
                              "Run this again once the file can be written\n")
        self.assertEqual(self.keychain.saved, {})
        code, out, _err = self.run("key", "--remove")                       # again, once it can be
        self.assertEqual((code, out), (0, "There was no key for OpenAI in the keychain.\n"))
        self.assertNotIn(settings.KEYCHAIN, self.run.saved())

        before = self.run.saved()
        with full:                              # and a setting command: nothing saved, and it says so
            code, out, err = self.run("model", "another")
        self.assertEqual((code, out), (2, ""))
        self.assertEqual(err, f"chronicle: nothing was saved. {where} cannot be written: PermissionError\n")
        self.assertEqual(self.run.saved(), before)

    def test_no_test_reaches_a_real_keychain(self):
        import helpers

        self.assertIsInstance(helpers.keychain.BACKEND, MemoryKeychain)


class KeyringPip:
    """In pip's place for the keyring package: what it was asked to install, and the answer it gives. An install
    that works leaves a keyring to import, as a real one does."""

    def __init__(self, keyring):
        self.asked, self.answer, self.keyring = [], (0, "Successfully installed\n"), keyring

    def __call__(self, argv, timeout):
        self.asked.append(argv[argv.index("--no-input") + 1:])
        if self.answer[0] == 0:
            sys.modules["keyring"] = self.keyring
        return self.answer


class KeyringPackageTests(unittest.TestCase):
    """chronicle key installs the keyring package itself, before it asks for the key, as chronicle provider installs
    a provider's package: nobody has a line to type between the two. Nothing here installs anything."""

    PYTHON = "/home/you/.chronicle/program/bin/python"
    INSTALLING = ("Installing what reaches this computer's keychain: keyring>=25,<26, from the Python Package Index, "
                  f"into the Python that runs Chronicle ({PYTHON}). This can take a minute.\n")

    def setUp(self):
        self.run = Run(temp_store_path())
        self.keyring = MemoryKeychain()
        self.pip = KeyringPip(self.keyring)
        self.wanted = ["keyring>=25,<26"]               # what this install's own record lists for the extra
        for patcher in (mock.patch.object(keychain, "BACKEND", None),
                        mock.patch.dict("sys.modules", {"keyring": None}),         # not installed
                        mock.patch.object(extras, "PIP", self.pip),
                        mock.patch.object(extras, "missing",
                                          lambda extra: list(self.wanted) if extra == "keychain" else []),
                        mock.patch.object(extras, "python", lambda: self.PYTHON)):
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_the_keyring_package_is_installed_before_the_key_is_asked_for(self):
        self.assertFalse(keychain.installed())
        code, out, err = self.run("key", "openai", tty=True, typed=TYPED_KEY)
        self.assertEqual((code, err), (0, ""))
        self.assertEqual((self.pip.asked, self.run.prompted), ([["keyring>=25,<26"]], 1))
        self.assertTrue(out.startswith(self.INSTALLING + "Installed.\nSaved the key for OpenAI in this computer's "
                                       "keychain, as OPENAI_API_KEY."), out)
        self.assertEqual(self.keyring.saved, {(keychain.SERVICE, "OPENAI_API_KEY"): TYPED_KEY})
        self.assertEqual(self.run.saved()[settings.KEYCHAIN], ["OPENAI_API_KEY"])
        self.assertNotIn(TYPED_KEY, out)
        self.assertTrue(keychain.installed())
        self.assertEqual(self.run("key", "google", tty=True, typed=TYPED_KEY)[0], 0)     # there now: not installed again
        self.assertEqual(self.pip.asked, [["keyring>=25,<26"]])

    def test_an_install_that_fails_asks_for_no_key_and_says_what_pip_said(self):
        self.pip.answer = (1, "Collecting keyring\nERROR: Could not find a version that satisfies the requirement\n")
        code, out, err = self.run("key", "openai", tty=True, typed=TYPED_KEY)
        self.assertEqual((code, self.run.prompted), (2, 0))
        line = extras.typed([self.PYTHON, "-m", "pip", "install", "keyring>=25,<26"])
        self.assertEqual(out, self.INSTALLING + "It could not be installed. The end of what pip said:\n"
                         "  Collecting keyring\n  ERROR: Could not find a version that satisfies the requirement\n"
                         f"This step needs the network. To try again, run this command again, or: {line}\n")
        self.assertEqual(err, "chronicle: no key was asked for, and nothing was saved: the keyring package, which "
                              "reaches this computer's keychain, could not be installed. In a container or on a "
                              "server, set OPENAI_API_KEY in the environment instead.\n")
        self.assertEqual((self.keyring.saved, self.run.saved()), ({}, {}))

    def test_nothing_is_installed_where_no_key_can_be_asked_for(self):
        code, out, err = self.run("key", "openai")                          # no terminal to ask at
        self.assertEqual((code, out, self.pip.asked, self.run.prompted), (2, "", [], 0))
        self.assertIn("run it in your own terminal", err)
        self.assertEqual(self.run("key", "mystery", tty=True)[0], 2)        # no provider to ask it for
        self.assertEqual(self.pip.asked, [])

    def test_where_chronicle_was_not_installed_with_pip_nothing_is_installed_and_the_message_says_why(self):
        """As in the container, which runs the code where it lies with the packages its image was built with. A key
        belongs in the environment there."""
        self.wanted = []                                # no record of an install lists nothing to install
        code, out, err = self.run("key", "openai", tty=True, typed=TYPED_KEY)
        self.assertEqual((code, out, self.pip.asked, self.run.prompted), (2, "", [], 0))    # said before the key is typed
        self.assertIn(extras.not_installed("keyring", "keychain"), err)
        self.assertIn("the keyring package is not installed (it comes with Chronicle's keychain extra", err)
        self.assertIn("set OPENAI_API_KEY in the environment instead", err)

    def test_a_computer_with_no_keychain_is_told_so_after_the_install_and_before_the_key(self):
        fail_type = type("Keyring", (), {"__module__": "keyring.backends.fail"})
        self.pip.keyring = mock.Mock(get_keyring=mock.Mock(return_value=fail_type()))
        code, out, err = self.run("key", "openai", tty=True, typed=TYPED_KEY)
        self.assertEqual((code, self.pip.asked, self.run.prompted), (2, [["keyring>=25,<26"]], 0))
        self.assertEqual(out, self.INSTALLING + "Installed.\n")
        self.assertIn("nothing was saved: this computer has no keychain the keyring package can reach. In a "
                      "container or on a server, set OPENAI_API_KEY in the environment instead.", err)

    def test_taking_a_key_out_installs_nothing(self):
        code, out, err = self.run("key", "openai", "--remove")
        self.assertEqual((code, out, self.pip.asked), (2, "", []))
        self.assertIn("the key was not removed: the keyring package is not installed", err)


class Pip:
    """In pip's place: what it was asked to install, and the answer it gives."""

    def __init__(self, code=0, said="Successfully installed\n"):
        self.asked, self.answer = [], (code, said)

    def __call__(self, argv, timeout):
        self.asked.append(argv[argv.index("--no-input") + 1:])
        return self.answer


class ProviderPackageTests(unittest.TestCase):
    """Picking a provider installs what reaches it, into the Python that runs Chronicle, so nobody has a line to
    type: the provider's own package by its own name, never Chronicle. Nothing here installs anything."""

    WANTED = {"anthropic": ["anthropic>=1.15,<2"], "openai": ["openai>=1.109.1,<4"],
              "bedrock": ["anthropic>=1.15,<2", "boto3>=1.28.57,<2"]}

    def setUp(self):
        self.run = Run(temp_store_path())
        self.pip = Pip()
        self.lacking = set(self.WANTED)                 # the extras whose packages this Chronicle does not have
        for patcher in (mock.patch.object(extras, "PIP", self.pip),
                        mock.patch.object(extras, "missing",
                                          lambda extra: list(self.WANTED[extra]) if extra in self.lacking else []),
                        mock.patch.object(extras, "python", lambda: "/home/you/.chronicle/program/bin/python")):
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_picking_a_provider_installs_its_package_and_says_what_and_where(self):
        code, out, err = self.run("provider", "anthropic")
        self.assertEqual((code, err), (0, ""))
        self.assertEqual(self.pip.asked, [["anthropic>=1.15,<2"]])
        self.assertIn("The service reads it when it next starts.\n"
                      "Installing what reaches Anthropic: anthropic>=1.15,<2, from the Python Package Index, into "
                      "the Python that runs Chronicle (/home/you/.chronicle/program/bin/python). This can take a "
                      "minute.\nInstalled.\n", out)
        self.assertNotIn("Before it can call a model", out)
        self.assertEqual(self.run.saved(), {"CHRONICLE_PROVIDER": "anthropic"})

    def test_what_is_already_there_is_not_installed_again(self):
        self.lacking.clear()
        code, out, _err = self.run("provider", "openai")
        self.assertEqual((code, self.pip.asked), (0, []))
        self.assertNotIn("Installing", out)

    def test_bedrock_gets_awss_library_too_and_two_providers_on_one_package_ask_once(self):
        code, out, _err = self.run("provider", "bedrock", "--model", "us.anthropic.claude-haiku-5-5")
        self.assertEqual((code, self.pip.asked), (0, [["anthropic>=1.15,<2", "boto3>=1.28.57,<2"]]))
        self.assertIn("Installing what reaches Amazon Bedrock: anthropic>=1.15,<2, boto3>=1.28.57,<2, from", out)
        self.pip.asked.clear()
        code, out, _err = self.run("provider", "openai", OPENAI_API_KEY=KEY_A, GROQ_API_KEY=KEY_A,
                                   CHRONICLE_FALLBACK_MODELS="groq=some-model")
        self.assertEqual((code, self.pip.asked), (0, [["openai>=1.109.1,<4"]]))        # one package reaches both
        self.assertIn("Installing what reaches OpenAI and Groq: openai>=1.109.1,<4, from", out)

    def test_a_fallback_on_another_provider_brings_its_package_too(self):
        self.lacking.discard("anthropic")
        self.run("provider", "anthropic")
        self.assertEqual(self.pip.asked, [])
        code, out, _err = self.run("fallbacks", "openai=some-model")
        self.assertEqual((code, self.pip.asked), (0, [["openai>=1.109.1,<4"]]))
        self.assertIn("Installing what reaches OpenAI: openai>=1.109.1,<4, from", out)

    def test_another_setting_installs_nothing(self):
        self.lacking.discard("openai")
        self.run("provider", "openai")
        self.lacking.add("openai")                      # gone since: said by the note, as before, not installed
        with mock.patch("parsica_chronicle.llm.sdk_missing", return_value="the openai package is not installed"):
            for words in (("model", "some-model"), ("effort", "high"), ("price", "1", "2"), ("copies", "off")):
                with self.subTest(words=words):
                    code, out, _err = self.run(*words)
                    self.assertEqual((code, self.pip.asked), (0, []))
                    self.assertNotIn("Installing", out)

    def test_switching_off_installs_nothing(self):
        code, out, _err = self.run("provider", "none")
        self.assertEqual((code, self.pip.asked), (0, []))
        self.assertNotIn("Installing", out)

    def test_a_refused_change_installs_nothing(self):
        code, _out, err = self.run("provider", "azure")
        self.assertEqual((code, self.pip.asked), (2, []))
        self.assertIn("nothing was saved", err)

    def test_an_install_that_fails_says_what_pip_said_and_the_line_and_ends_as_a_failure(self):
        self.pip.answer = (1, "Collecting openai\nERROR: Could not find a version that satisfies the requirement\n")
        note = "the openai package is not installed"
        with mock.patch("parsica_chronicle.llm.sdk_missing", return_value=note):
            code, out, err = self.run("provider", "openai")
        self.assertEqual((code, err), (1, ""))
        self.assertEqual(self.run.saved(), {"CHRONICLE_PROVIDER": "openai"})       # the provider itself was saved
        line = extras.typed(["/home/you/.chronicle/program/bin/python", "-m", "pip", "install", "openai>=1.109.1,<4"])
        self.assertIn("It could not be installed. The end of what pip said:\n  Collecting openai\n  ERROR: Could not "
                      "find a version that satisfies the requirement\nThis step needs the network. To try again, run "
                      f"this command again, or: {line}\n"
                      f"Before it can call a model: {note}. The background work stays off until then.\n", out)
        self.assertNotIn("Installed.", out)

    def test_where_chronicle_was_not_installed_with_pip_nothing_is_installed_and_the_note_says_why(self):
        """As in the container, which runs the code where it lies with the packages its image was built with."""
        self.lacking.clear()                            # no record of an install lists nothing to install
        note = extras.not_installed("openai")
        with mock.patch("parsica_chronicle.llm.sdk_missing", return_value=note):
            code, out, _err = self.run("provider", "openai")
        self.assertEqual((code, self.pip.asked), (0, []))
        self.assertIn(f"Before it can call a model: {note}. The background work stays off until then.\n", out)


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
