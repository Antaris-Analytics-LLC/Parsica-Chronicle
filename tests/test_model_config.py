"""The worker's settings: the model chain, the effort, the keys, the concurrency; and the schema 2 to 3 migration."""

import sqlite3
import tempfile
import unittest

from parsica_chronicle.config import ConfigError, load
from parsica_chronicle.store import SCHEMA_VERSION, Store

from fakes import KEY_A, KEY_B
from helpers import TOKEN, rewind


def env(**extra):
    return {"CHRONICLE_STORE_PATH": tempfile.mkdtemp(prefix="chronicle-test-"), "CHRONICLE_TOKENS": TOKEN,
            **extra}


class ModelSettingsTests(unittest.TestCase):
    def test_defaults(self):
        config = load(env())
        self.assertEqual(config.model, "claude-haiku-5-5")                  # the small model first
        self.assertEqual(config.fallback_models, ("claude-sonnet-5-5", "claude-sonnet-5", "claude-sonnet-4-6"))
        self.assertEqual(config.models, ("claude-haiku-5-5", "claude-sonnet-5-5", "claude-sonnet-5", "claude-sonnet-4-6"))
        self.assertEqual(config.effort, "low")
        self.assertEqual(config.worker_concurrency, 2)
        self.assertEqual(config.api_keys, ())
        self.assertEqual(config.notes, ())
        self.assertEqual(load(env(CHRONICLE_INGEST_CAP="25")).notes,        # no cap since ingest-4: a note says so
                         ("CHRONICLE_INGEST_CAP is set and no longer read: every record the model returns is written",))

    def test_primary_and_fallbacks(self):
        config = load(env(CHRONICLE_MODEL=" claude-haiku-5-5 ",
                          CHRONICLE_FALLBACK_MODELS="claude-sonnet-5-5, claude-haiku-5-5,claude-sonnet-4-6"))
        self.assertEqual(config.model, "claude-haiku-5-5")                                    # the space taken off
        self.assertEqual(config.fallback_models, ("claude-sonnet-5-5", "claude-sonnet-4-6"))  # the primary once
        self.assertEqual(load(env(CHRONICLE_MODEL="Some-Model")).model, "Some-Model")         # kept as typed
        self.assertEqual(load(env(CHRONICLE_FALLBACK_MODELS="none")).fallback_models, ())
        self.assertEqual(load(env(CHRONICLE_FALLBACK_MODELS="")).fallback_models, ())

    def test_bad_values_are_errors(self):
        for name, value in (("CHRONICLE_MODEL", "not a model"), ("CHRONICLE_FALLBACK_MODELS", "ok-model, $bad"),
                            ("CHRONICLE_EFFORT", "lowest"), ("CHRONICLE_WORKER_CONCURRENCY", "0"),
                            ("CHRONICLE_WORKER_CONCURRENCY", "17")):
            with self.subTest(name=name, value=value), self.assertRaises(ConfigError) as ctx:
                load(env(**{name: value}))
            self.assertIn(name, str(ctx.exception))

    def test_keys_are_labelled_and_never_shown(self):
        config = load(env(ANTHROPIC_API_KEY=KEY_A, ANTHROPIC_API_KEY_BACKFILL=KEY_B, ANTHROPIC_API_KEY_EMPTY="",
                          CHRONICLE_PROVIDER="anthropic"))
        self.assertEqual([k.label for k in config.api_keys], ["default", "backfill"])
        self.assertEqual([k.value for k in config.api_keys], [KEY_A, KEY_B])
        for shown in (repr(config), repr(config.api_keys), str(config)):
            self.assertNotIn(KEY_A, shown)
            self.assertNotIn(KEY_B, shown)
            self.assertNotIn(TOKEN, shown)

    def test_the_old_haiku_setting_is_ignored(self):
        config = load(env(HAIKU_MODEL="claude-haiku-4-5"))
        self.assertEqual(config.model, "claude-haiku-5-5")


class MigrationTests(unittest.TestCase):
    def test_schema_2_store_moves_to_the_current_schema_and_keeps_its_jobs(self):
        path = tempfile.mkdtemp(prefix="chronicle-test-") + "/chronicle.db"
        Store(path)
        rewind(path, 2)
        conn = sqlite3.connect(path)
        conn.execute("INSERT INTO jobs (kind, target, state, attempts, created_at) "
                     "VALUES ('checkpoint', 's:1-10', 'queued', 0, '2026-10-18T00:00:00.000000Z')")
        conn.commit()
        conn.close()

        store = Store(path)
        self.assertEqual(SCHEMA_VERSION, 26)
        self.assertEqual(store.stats()["schema_version"], SCHEMA_VERSION)
        job = store.jobs(kind="checkpoint")[0]
        self.assertEqual((job["target"], job["state"], job["priority"], job["input_tokens"]), ("s:1-10", "queued", 0, 0))
        store.record_call(purpose="enrich", model="claude-haiku-5-5", outcome="ok", input_tokens=10, output_tokens=5)
        self.assertEqual(store.usage_by_day(1)[0]["calls"], 1)

    def test_schema_3_store_gains_the_sightings_table(self):
        path = tempfile.mkdtemp(prefix="chronicle-test-") + "/chronicle.db"
        store = Store(path)
        sid = store.mint_session("chat")["id"]
        rid = store.insert_record(kind="fact", text="Schema 3 had no sightings table", text_norm="schema 3 had no sightings table",
                                  source="stated", session=sid)
        rewind(path, 3)

        store = Store(path)
        self.assertEqual(store.stats()["schema_version"], SCHEMA_VERSION)
        self.assertEqual(store.stats()["counts"]["sightings"], 0)
        self.assertEqual(store.bump_sighting(rid, how="exact", similarity=1.0, session=sid, source="stated"), 2)
        self.assertEqual([(s["record_id"], s["how"], s["session"]) for s in store.sightings(rid)], [(rid, "exact", sid)])
        self.assertEqual(store.get_record(rid)["text"], "Schema 3 had no sightings table")


if __name__ == "__main__":
    unittest.main()
