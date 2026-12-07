"""The background work is off by default: nothing is queued, no model is called, and each session describes its
own writes. Switched on (CHRONICLE_PROVIDER), a model on the server does the describing instead.

No network: every model reply is the fake transport's, and the tests check that the default never asks for one.
"""

import hashlib
import io
import json
import logging
import os
import re
import unittest
from contextlib import redirect_stdout
from datetime import timedelta
from unittest import mock

from starlette.testclient import TestClient

from parsica_chronicle import enrich
from parsica_chronicle.__main__ import main
from parsica_chronicle.app import create_app
from parsica_chronicle.config import ConfigError
from parsica_chronicle.store import Store, utcnow
from parsica_chronicle.tools import NOT_DESCRIBED, instructions, tool_specs
from parsica_chronicle.worker import Worker

from fakes import KEY_A, FakeTransport, by_job, ok_reply
from helpers import BACKGROUND, TOKEN, fail, make_config, make_ctx, ok, open_session, record_id

UUID = "3c2d1e0f-9a8b-4c7d-8e6f-5a4b3c2d1e0f"
CODEX = "codex-default-session"
GITHUB = "gh" + "p_" + "F" * 36          # assembled here, not a real token
KEY = {"ANTHROPIC_API_KEY": KEY_A}       # a key in the environment, which is not a switch
AUTH = {"Authorization": f"Bearer {TOKEN}"}

GIST = "How often the release tooling tries again after a failure."
KEYWORDS = ["rollout", "backoff", "retry policy"]
QUERIES = ["How many times does the deploy script retry?"]
FACT = "The deploy script retries three times before it gives up"

logging.getLogger("parsica_chronicle.worker").addHandler(logging.NullHandler())
logging.getLogger("parsica_chronicle.worker").propagate = False


def hook(event, session=UUID, **fields):
    return {"session_id": session, "cwd": "/home/user/Website", "hook_event_name": event, **fields}


def codex_hook(event, **fields):
    body = {"session_id": CODEX, "subject": "website", "cwd": "/workspace/website", "hook_event_name": event, **fields}
    encoded = json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    body["event_id"] = hashlib.sha256(encoded).hexdigest()
    return body


def turns(client, count, start=1):
    """Claude Code turns through the hook routes, as a session would send them."""
    for i in range(start, start + count):
        assert client.post("/hooks/turn", json=hook("UserPromptSubmit", prompt=f"Step {i}, please"),
                           headers=AUTH).status_code == 204
        assert client.post("/hooks/turn", json=hook("Stop", last_assistant_message=f"Step {i} is in."),
                           headers=AUTH).status_code == 204


def codex_turns(client, count, start=1):
    for i in range(start, start + count):
        for event, field in (("UserPromptSubmit", "prompt"), ("Stop", "last_assistant_message")):
            body = codex_hook(event, turn_id=f"turn-{i}", **{field: f"Codex {field} {i}"})
            assert client.post("/hooks/turn?surface=codex", json=body, headers=AUTH).status_code == 200


class SwitchTests(unittest.TestCase):
    def test_off_by_default_and_a_key_does_not_switch_it_on(self):
        config = make_config(**KEY, OPENAI_API_KEY=KEY_A)
        self.assertEqual((config.provider, config.background), ("none", False))
        self.assertEqual(config.api_keys, ())                                      # not even read

    def test_naming_the_api_switches_it_on(self):
        for given, provider, background in (("anthropic", "anthropic", True), (" Anthropic ", "anthropic", True),
                                            ("none", "none", False), ("", "none", False)):
            config = make_config(CHRONICLE_PROVIDER=given)
            self.assertEqual((config.provider, config.background), (provider, background), given)

    def test_an_unknown_api_is_refused(self):
        with self.assertRaises(ConfigError) as caught:
            make_config(CHRONICLE_PROVIDER="some-other-api")
        self.assertIn("CHRONICLE_PROVIDER must be one of none, anthropic, openai", str(caught.exception))


class DescribedWriteTests(unittest.TestCase):
    def setUp(self):
        self.ctx = make_ctx(**KEY)
        self.store = self.ctx.store
        self.sid = open_session(self.ctx)

    def record(self, text=FACT, **args):
        return ok(self.ctx, "memory_record", session=self.sid, kind="fact", text=text, source="stated", **args)

    def test_a_record_is_stored_with_what_its_session_gave_and_nothing_is_queued(self):
        reply = self.record(gist=GIST, keywords=KEYWORDS, search_queries=QUERIES)
        rid = record_id(reply)
        self.assertIn("a gist, 3 keywords, 1 search query", reply)
        self.assertNotIn(NOT_DESCRIBED, reply)
        rec = self.store.get_record(rid)
        self.assertEqual((rec["gist"], rec["keywords"], rec["search_queries"]),
                         (GIST, "\n".join(KEYWORDS), QUERIES[0]))
        self.assertTrue(rec["enriched_at"])
        self.assertEqual(self.store.entry_for_enrich("record", rid)["enrichment"],
                         {"by": "session", "gist": GIST, "keywords": KEYWORDS, "search_queries": QUERIES})
        self.assertEqual(self.store.jobs(), [])
        # The keywords are in the index: a word only they carry finds the record, at once.
        self.assertIn(rid, ok(self.ctx, "memory_search", session=self.sid, query="rollout"))

    def test_a_journal_entry_is_stored_the_same_way(self):
        reply = ok(self.ctx, "journal_write", session=self.sid, kind="note", subject="website",
                   text="Done: the deploy script now retries three times.", gist=GIST, keywords=KEYWORDS,
                   search_queries=QUERIES, **{"for": "all"})
        self.assertIn(", subject website, for all sessions, with a gist, 3 keywords, 1 search query", reply)
        self.assertNotIn(NOT_DESCRIBED, reply)
        [entry] = self.store.journal_entries(kinds=["note"], limit=5)
        self.assertEqual((entry["gist"], entry["keywords"], entry["search_queries"]),
                         (GIST, "\n".join(KEYWORDS), QUERIES[0]))
        self.assertTrue(entry["enriched_at"])
        self.assertEqual(self.store.jobs(), [])
        self.assertIn(entry["id"], ok(self.ctx, "memory_search", session=self.sid, query="backoff"))

    def test_a_write_that_came_with_none_is_written_and_says_so(self):
        reply = self.record()
        rec = self.store.get_record(record_id(reply))
        self.assertEqual((rec["gist"], rec["keywords"], rec["search_queries"], rec["enriched_at"]), ("", "", "", None))
        self.assertIn("\n" + NOT_DESCRIBED + "\n\n", reply)                  # its own line, before the trailer
        note = ok(self.ctx, "journal_write", session=self.sid, kind="note", text="A note with nothing beside it.")
        self.assertIn("\n" + NOT_DESCRIBED + "\n\n", note)
        self.assertEqual(self.store.jobs(), [])

    def test_part_of_it_is_enough(self):
        reply = self.record(gist=GIST)
        self.assertIn("· a gist\n", reply)
        self.assertNotIn(NOT_DESCRIBED, reply)
        rec = self.store.get_record(record_id(reply))
        self.assertEqual((rec["gist"], rec["keywords"], rec["search_queries"]), (GIST, "", ""))
        only_keywords = self.record("The health route needs the token too", keywords=["monitoring"])
        self.assertIn("· 1 keyword\n", only_keywords)

    def test_fields_are_cut_to_the_ranges_and_the_write_goes_through(self):
        reply = self.record(gist="G" * 600,
                            keywords=[f"keyword {n}" for n in range(30)] + ["Keyword 3", "K" * 200],
                            search_queries=[f"What is step {n}?" for n in range(5)])
        self.assertIn("a gist, 15 keywords, 3 search queries", reply)
        rec = self.store.get_record(record_id(reply))
        self.assertEqual(len(rec["gist"]), enrich.GIST_MAX)
        self.assertEqual(rec["keywords"].split("\n"), [f"keyword {n}" for n in range(15)])
        self.assertEqual(rec["search_queries"].split("\n"), [f"What is step {n}?" for n in range(3)])
        long = self.record("The archive job runs nightly", keywords=["K" * 200, "k" * 200, "  "])
        self.assertEqual(self.store.get_record(record_id(long))["keywords"], "K" * 80)     # cut, and the repeat dropped

    def test_one_string_is_taken_as_a_list(self):
        reply = self.record(gist="  Several   lines\nbecome one. ", keywords="rollout, backoff\nretry policy",
                            search_queries="How many retries, at most?\nWhere is the script?")
        rec = self.store.get_record(record_id(reply))
        self.assertEqual(rec["gist"], "Several lines become one.")
        self.assertEqual(rec["keywords"].split("\n"), KEYWORDS)
        self.assertEqual(rec["search_queries"].split("\n"), ["How many retries, at most?", "Where is the script?"])

    def test_a_field_that_is_no_list_is_refused_and_nothing_is_written(self):
        self.assertIn("keywords must be a list of strings", fail(
            self.ctx, "memory_record", session=self.sid, kind="fact", text=FACT, source="stated", keywords=7))
        self.assertIn("search_queries must be a list of strings", fail(
            self.ctx, "journal_write", session=self.sid, kind="note", text="A note", search_queries={"q": 1}))
        self.assertIn("gist must be a string", fail(
            self.ctx, "journal_write", session=self.sid, kind="note", text="A note", gist=["one", "two"]))
        counts = self.store.stats()["counts"]
        self.assertEqual((counts["records"], counts["journal"]), (0, 0))

    def test_a_credential_in_any_field_refuses_the_write(self):
        cases = (
            ("gist", {"gist": "Use " + GITHUB + " to push"}, "a GitHub token"),
            ("gist", {"gist": "g" * 500 + " " + GITHUB}, "a GitHub token"),          # past the cut: seen as it came
            ("keywords", {"keywords": ["rollout", TOKEN]}, "a Chronicle token"),
            ("search_queries", {"search_queries": "Is " + GITHUB.upper() + " the key?"}, None),
            ("search_queries", {"search_queries": ["Where is " + GITHUB + " kept?"]}, "a GitHub token"),
        )
        for field, given, label in cases:
            with self.subTest(field=field, label=label):
                if label is None:                               # upper case is no GitHub token: it passes
                    self.record("A fact beside a harmless question", **given)
                    continue
                for tool, args in (("memory_record", {"kind": "fact", "source": "stated", "text": FACT}),
                                   ("journal_write", {"kind": "note", "text": "A note"})):
                    text = fail(self.ctx, tool, session=self.sid, **args, **given)
                    self.assertIn(f"refused: the {field} field contains what looks like {label}", text)
                    self.assertIn("nothing was written", text)
                    self.assertNotIn(GITHUB, text)
                    self.assertNotIn(TOKEN, text)
        counts = self.store.stats()["counts"]
        self.assertEqual((counts["records"], counts["journal"]), (1, 0))

    def test_a_repeat_changes_nothing_on_the_record_already_there(self):
        rid = record_id(self.record())
        again = self.record(gist=GIST, keywords=KEYWORDS)
        self.assertIn(f"already in the store as {rid}", again)
        self.assertNotIn(NOT_DESCRIBED, again)
        rec = self.store.get_record(rid)
        self.assertEqual((rec["gist"], rec["keywords"], rec["enriched_at"]), ("", "", None))

    def test_the_ingest_switch_is_kept_and_says_it_does_nothing_yet(self):
        text = ok(self.ctx, "memory_open", session=self.sid, ingest=False)
        self.assertIn("Ingest is off for this session, and kept for later: the background work is off", text)
        self.assertEqual(self.store.get_session(self.sid)["ingest_on"], 0)
        self.assertNotIn("Ingest is off", ok(self.ctx, "memory_open", session=self.sid))     # nothing to remind of
        self.assertIn("Ingest is on for this session, and kept for later",
                      ok(self.ctx, "memory_open", session=self.sid, ingest=True))


class NothingRunsTests(unittest.TestCase):
    """The service on its defaults, with a key in the environment: it mirrors, and that is all."""

    def setUp(self):
        self.config = make_config(**KEY)
        self.store = Store(self.config.db_path)
        self.transport = FakeTransport(default=by_job())
        self.app = create_app(self.config, self.store, self.transport)

    def session(self, session_id=UUID):
        return self.store.get_session(session_id)

    def test_the_worker_stays_off_and_health_says_why(self):
        with TestClient(self.app) as client:
            ctx = make_ctx(str(self.config.store_path), **KEY)
            sid = open_session(ctx)
            ok(ctx, "memory_record", session=sid, kind="fact", text=FACT, source="stated", gist=GIST)
            ok(ctx, "memory_record", session=sid, kind="fact", text="The health route needs the token", source="stated")
            health = client.get("/health", headers=AUTH).json()
        worker = health["worker"]
        self.assertEqual((worker["state"], worker["provider"]), ("off", "none"))
        self.assertIn("CHRONICLE_PROVIDER is not set", worker["reason"])
        self.assertEqual(worker["keys"], [])                                         # the key was never read
        self.assertEqual(health["jobs_by_kind"], {})
        self.assertEqual(health["enrichment"]["records"],
                         {"total": 2, "enriched": 1, "by_session": 1, "unenriched": 1, "other_model_or_prompt": 0})
        self.assertEqual(health["usage"], [])
        self.assertEqual(self.transport.calls, [])
        self.assertNotIn(KEY_A, json.dumps(health))

    def test_turns_are_mirrored_and_no_checkpoint_is_queued_at_ten_or_at_the_end(self):
        with TestClient(self.app) as client:
            self.assertEqual(client.post("/hooks/start", json=hook("SessionStart"), headers=AUTH).status_code, 200)
            turns(client, 12)
            self.assertEqual(client.post("/hooks/end", json=hook("SessionEnd", reason="exit"),
                                         headers=AUTH).status_code, 204)
        session = self.session()
        self.assertEqual((session["turn_count"], session["last_checkpoint_turn"]), (12, 12))
        self.assertTrue(session["ended_at"])
        self.assertEqual(len(self.store.turns_between(UUID, 1, 12)), 12)       # the mirror itself goes on
        self.assertEqual(self.store.jobs(), [])
        self.assertEqual(self.transport.calls, [])

    def test_switched_on_later_it_starts_after_the_turns_it_was_off_for(self):
        with TestClient(self.app) as client:
            client.post("/hooks/start", json=hook("SessionStart"), headers=AUTH)
            turns(client, 12)
        self.assertEqual(self.store.jobs(), [])

        config = make_config(str(self.config.store_path), **KEY, **BACKGROUND)
        worker = Worker(self.store, config, self.transport, poll_seconds=0.05)
        self.addCleanup(worker.stop, 2)
        # Idle for hours, with twelve turns no checkpoint covers: the sweep still leaves them alone.
        self.assertEqual(worker.sweep(utcnow() + timedelta(hours=3)), [])
        client = TestClient(create_app(config, self.store, self.transport))
        turns(client, 8, start=13)
        self.assertEqual(self.store.jobs(kind="checkpoint"), [])     # the next stretch is ten turns after the mark
        turns(client, 2, start=21)
        self.assertEqual([job["target"] for job in self.store.jobs(kind="checkpoint")], [f"{UUID}:13-22"])
        self.assertTrue(worker.run_once())
        [checkpoint] = self.store.journal_entries(kinds=["checkpoint"], session=UUID, limit=5)
        self.assertEqual((checkpoint["turns_from"], checkpoint["turns_to"]), (13, 22))
        [call] = [c for c in self.transport.calls if "Previous checkpoint" in c["user"]]
        self.assertIn("Stretch: turns 13 to 22", call["user"])
        self.assertNotIn("Step 12, please", call["user"])
        self.assertIn("Step 13, please", call["user"])

    def test_switched_off_again_the_turns_in_between_are_settled_at_the_end(self):
        on = make_config(str(self.config.store_path), **KEY, **BACKGROUND)
        client = TestClient(create_app(on, self.store, self.transport))
        client.post("/hooks/start", json=hook("SessionStart"), headers=AUTH)
        turns(client, 4)                                                        # four turns while it was on
        with TestClient(self.app) as off:
            self.assertEqual(off.post("/hooks/end", json=hook("SessionEnd"), headers=AUTH).status_code, 204)
        self.assertEqual(self.store.jobs(), [])                                 # no final checkpoint for them
        self.assertEqual(self.session()["last_checkpoint_turn"], 4)

    def test_codex_turns_queue_nothing_either_and_a_later_switch_starts_after_them(self):
        with TestClient(self.app) as client:
            start = codex_hook("SessionStart", source="startup")
            self.assertEqual(client.post("/hooks/start?surface=codex", json=start, headers=AUTH).status_code, 200)
            codex_turns(client, 12)
        session = self.session(CODEX)
        self.assertEqual((session["turn_count"], session["last_checkpoint_turn"]), (12, 12))
        self.assertEqual(self.store.jobs(), [])

        on = make_config(str(self.config.store_path), **KEY, **BACKGROUND)
        client = TestClient(create_app(on, self.store, self.transport))
        codex_turns(client, 10, start=13)
        self.assertEqual([job["target"] for job in self.store.jobs(kind="checkpoint")], [f"{CODEX}:13-22"])
        end = codex_hook("SessionEnd")
        with TestClient(self.app) as off:                                       # and off again for the end
            self.assertEqual(off.post("/hooks/end?surface=codex", json=end, headers=AUTH).status_code, 200)
        self.assertEqual(len(self.store.jobs(kind="checkpoint")), 1)


class SwitchedOnTests(unittest.TestCase):
    def setUp(self):
        self.ctx = make_ctx(**KEY, **BACKGROUND)
        self.store = self.ctx.store
        self.store.use_secrets(self.ctx.config.tokens)
        self.sid = open_session(self.ctx)
        self.transport = FakeTransport()
        self.worker = Worker(self.store, self.ctx.config, self.transport, poll_seconds=0.05)
        self.addCleanup(self.worker.stop, 2)

    def test_what_a_session_gave_is_stored_at_once_and_the_models_replaces_it(self):
        reply = ok(self.ctx, "memory_record", session=self.sid, kind="fact", text=FACT, source="stated",
                   gist=GIST, keywords=KEYWORDS)
        rid = record_id(reply)
        self.assertEqual(self.store.latest_job("enrich", f"record:{rid}")["state"], "queued")
        self.assertEqual(self.store.get_record(rid)["gist"], GIST)             # findable before the worker runs
        self.assertIn(rid, ok(self.ctx, "memory_search", session=self.sid, query="rollout"))
        self.assertTrue(self.worker.run_once())
        rec = self.store.get_record(rid)
        self.assertTrue(rec["gist"].startswith("The server fills search metadata"))
        self.assertNotIn("rollout", rec["keywords"])
        meta = self.store.entry_for_enrich("record", rid)["enrichment"]
        self.assertEqual(meta["requested_model"], self.ctx.config.model)
        self.assertNotIn("by", meta)

    def test_the_enrichment_names_the_model_its_provider_said_answered(self):
        """The model the provider says answered, beside the one asked for."""
        self.transport.default = lambda model, user: ok_reply(model + "-20261001")
        rid = record_id(ok(self.ctx, "memory_record", session=self.sid, kind="fact", text=FACT, source="stated"))
        self.assertTrue(self.worker.run_once())
        meta = self.store.entry_for_enrich("record", rid)["enrichment"]
        self.assertEqual((meta["model"], meta["requested_model"]),
                         (self.ctx.config.model + "-20261001", self.ctx.config.model))

    def test_a_name_from_the_provider_that_carries_a_credential_is_not_the_enrichments(self):
        self.transport.default = lambda model, user: ok_reply(GITHUB)
        rid = record_id(ok(self.ctx, "memory_record", session=self.sid, kind="fact", text=FACT, source="stated"))
        self.assertTrue(self.worker.run_once())
        meta = self.store.entry_for_enrich("record", rid)["enrichment"]
        self.assertEqual(meta["model"], self.ctx.config.model)
        self.assertNotIn(GITHUB, json.dumps(meta))

    def test_a_bare_write_is_not_asked_for_anything(self):
        reply = ok(self.ctx, "memory_record", session=self.sid, kind="fact", text=FACT, source="stated")
        self.assertNotIn(NOT_DESCRIBED, reply)
        note = ok(self.ctx, "journal_write", session=self.sid, kind="note", text="A note")
        self.assertNotIn(NOT_DESCRIBED, note)
        self.assertEqual(sorted(job["kind"] for job in self.store.jobs()), ["enrich", "enrich"])

    def test_the_backlog_and_the_backfill_count_what_sessions_described(self):
        model = self.ctx.config.model
        plain = dict(kind="fact", source="stated")
        described = self.store.insert_record(text="described by its session", text_norm="b1", **plain,
                                             enrichment=enrich.from_session(GIST, KEYWORDS, QUERIES))
        bare = self.store.insert_record(text="never described", text_norm="b2", **plain)
        current = self.store.insert_record(text="described by this model", text_norm="b3", **plain)
        other = self.store.insert_record(text="described by another model", text_norm="b4", **plain)
        fields = dict(gist="g", keywords="k", search_queries="q", tags=[], subject=None)
        self.store.write_enrichment("record", current, enrichment={
            "requested_model": model, "prompt_version": enrich.PROMPT_VERSION}, **fields)
        self.store.write_enrichment("record", other, enrichment={
            "requested_model": "claude-haiku-5-5", "prompt_version": enrich.PROMPT_VERSION}, **fields)
        self.assertEqual(self.store.enrichment_backlog(model, enrich.PROMPT_VERSION)["records"],
                         {"total": 4, "enriched": 3, "by_session": 1, "unenriched": 1, "other_model_or_prompt": 1})
        self.assertEqual(self.store.entries_to_enrich(model, enrich.PROMPT_VERSION),
                         [("record", described, True), ("record", bare, False), ("record", other, False)])
        dry = enrich.queue_backfill(self.store, model, dry_run=True)
        self.assertEqual((dry["entries"], dry["by_session"], dry["queued"]), (3, 1, 0))


class ToolTextTests(unittest.TestCase):
    WRITES = ("journal_write", "memory_record")

    @staticmethod
    def by_name(specs):
        return {spec["name"]: spec for spec in specs}

    def test_by_default_the_two_write_tools_ask_for_the_metadata(self):
        specs = self.by_name(tool_specs())
        for name in self.WRITES:
            properties = specs[name]["inputSchema"]["properties"]
            for field in enrich.SESSION_FIELDS:
                self.assertIn(field, properties, name)
                self.assertTrue(properties[field]["description"])
            self.assertIn("pass gist, keywords and search_queries", specs[name]["description"])
            self.assertEqual([f for f in enrich.SESSION_FIELDS if f in specs[name]["inputSchema"].get("required", [])], [])
        self.assertNotIn("ingest", specs["memory_open"]["inputSchema"]["properties"])
        self.assertIn("give gist, keywords and search_queries", instructions())

    def test_switched_on_the_tools_are_told_without_it(self):
        specs = self.by_name(tool_specs(True))
        for name in self.WRITES:
            for field in enrich.SESSION_FIELDS:
                self.assertNotIn(field, specs[name]["inputSchema"]["properties"])
            self.assertNotIn("gist", specs[name]["description"])
        self.assertIn("ingest", specs["memory_open"]["inputSchema"]["properties"])
        self.assertNotIn("gist", instructions(True))

    def test_the_same_eleven_tools_either_way_and_no_list_shares_its_parts(self):
        default, on = tool_specs(), tool_specs(True)
        self.assertEqual([spec["name"] for spec in default], [spec["name"] for spec in on])
        self.assertEqual(len(default), 11)
        for spec in default + on:
            self.assertNotIn(chr(0x2014), json.dumps(spec, ensure_ascii=False))
        default[2]["inputSchema"]["properties"].clear()                        # a caller's change stays its own
        self.assertIn("gist", self.by_name(tool_specs())["journal_write"]["inputSchema"]["properties"])

    def test_the_service_tells_each_client_by_its_setting(self):
        def told(**extra):
            client = TestClient(create_app(make_config(**extra)))
            opened = client.post("/mcp", headers=AUTH, json={"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
                "protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "claude-code", "version": "1"}}})
            listed = client.post("/mcp", headers={**AUTH, "Mcp-Session-Id": opened.headers["mcp-session-id"]},
                                 json={"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
            return opened.json()["result"]["instructions"], self.by_name(listed.json()["result"]["tools"])

        text, specs = told()
        self.assertIn("give gist, keywords and search_queries", text)
        self.assertIn("gist", specs["memory_record"]["inputSchema"]["properties"])
        text, specs = told(**BACKGROUND)
        self.assertNotIn("gist", text)
        self.assertNotIn("gist", specs["memory_record"]["inputSchema"]["properties"])


class OverMcpTests(unittest.TestCase):
    """One session on a service left on its defaults, through the door a client uses."""

    def test_described_writes_are_found_in_other_words_and_nothing_ran(self):
        transport = FakeTransport()
        with TestClient(create_app(make_config(**KEY), transport=transport)) as client:
            def call(name, **arguments):
                body = {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                        "params": {"name": name, "arguments": arguments}}
                result = client.post("/mcp", headers=AUTH, json=body).json()["result"]
                self.assertFalse(result["isError"], result)
                return result["content"][0]["text"]

            opened = call("memory_open", subject="website", surface="code")
            sid = re.search(r"Session (s_[a-z0-9]+)", opened).group(1)
            written = call("journal_write", session=sid, kind="checkpoint",
                           text="Done: the deploy script retries three times. Next: alert on the third failure.",
                           gist=GIST, keywords=KEYWORDS, search_queries=QUERIES)
            entry = re.search(r"checkpoint (j_[0-9a-f]+) written", written).group(1)
            stored = call("memory_record", session=sid, kind="decision", source="stated",
                          text="Alerts go to the on-call channel, never to email",
                          gist="Where failure notifications are sent.", keywords=["paging", "notifications"])
            self.assertIn(entry, call("memory_search", session=sid, query="rollout backoff"))
            self.assertIn(record_id(stored), call("memory_search", session=sid, query="paging"))
            self.assertIn("No hits", call("memory_search", session=sid, query="kubernetes"))
            health = client.get("/health", headers=AUTH).json()
        self.assertEqual((health["worker"]["state"], health["jobs_by_kind"]), ("off", {}))
        self.assertEqual((health["enrichment"]["journal"]["by_session"], health["enrichment"]["records"]["by_session"]),
                         (1, 1))
        self.assertEqual(transport.calls, [])


class CommandTests(unittest.TestCase):
    def setUp(self):
        self.ctx = make_ctx(**KEY)
        self.sid = open_session(self.ctx)
        ok(self.ctx, "memory_record", session=self.sid, kind="fact", text=FACT, source="stated", gist=GIST)
        self.env = {"CHRONICLE_STORE_PATH": str(self.ctx.config.store_path), **KEY}

    def run_main(self, argv, **extra):
        with mock.patch.dict(os.environ, {**self.env, **extra}, clear=True), \
                redirect_stdout(io.StringIO()) as out, mock.patch("sys.stderr", new_callable=io.StringIO) as err:
            code = main(argv)
        return code, out.getvalue(), err.getvalue()

    def test_the_enrich_command_does_nothing_until_the_api_is_named(self):
        for argv in (["enrich", "--check"], ["enrich", "--compare"], ["enrich", "--backfill"],
                     ["enrich", "--backfill", "--dry-run"]):
            code, out, err = self.run_main(argv)
            self.assertEqual((code, out), (2, ""), argv)
            self.assertIn("the background work is off", err)
            self.assertIn("CHRONICLE_PROVIDER", err)
        self.assertEqual(self.ctx.store.jobs(), [])

    def test_the_backfill_says_what_sessions_had_described(self):
        code, out, _err = self.run_main(["enrich", "--backfill", "--dry-run"], **BACKGROUND)
        self.assertEqual(code, 0)
        self.assertIn("1 entry needs enrichment with ", out)
        self.assertIn(" (1 record).", out)
        self.assertIn("1 of them carries metadata its own session wrote; the model's replaces it.", out)
        self.assertEqual(self.ctx.store.jobs(), [])

    def test_the_backfill_says_one_in_the_singular_and_more_in_the_plural_on_every_line(self):
        """The command once said "1 entries need enrichment", "(1 record)" beside "(2 record)", "1 of them carry"
        and "1 were already queued"."""
        code, out, _err = self.run_main(["enrich", "--backfill"], **BACKGROUND)
        self.assertEqual(code, 0)
        with_what = f"enrichment with {BACKGROUND['CHRONICLE_MODEL']} and prompt {enrich.PROMPT_VERSION}"
        self.assertEqual(out.splitlines()[:3], [
            f"1 entry needs {with_what} (1 record).",
            "1 of them carries metadata its own session wrote; the model's replaces it.",
            "queued 1; 0 were already queued."])
        ok(self.ctx, "memory_record", session=self.sid, kind="fact", text="The second fact of the two.",
           source="stated", gist="A second gist its session wrote.")
        ok(self.ctx, "journal_write", session=self.sid, kind="checkpoint", text="A checkpoint to enrich.")
        code, out, _err = self.run_main(["enrich", "--backfill"], **BACKGROUND)
        self.assertEqual(code, 0)
        self.assertEqual(out.splitlines()[:3], [
            f"3 entries need {with_what} (1 journal entry, 2 records).",
            "2 of them carry metadata their own session wrote; the model's replaces it.",
            "queued 2; 1 was already queued."])
        code, out, _err = self.run_main(["enrich", "--backfill"], **BACKGROUND)
        self.assertEqual(out.splitlines()[2], "queued 0; 3 were already queued.")
        ok(self.ctx, "journal_write", session=self.sid, kind="checkpoint", text="A second checkpoint to enrich.")
        code, out, _err = self.run_main(["enrich", "--backfill", "--dry-run"], **BACKGROUND)
        self.assertIn("(2 journal entries, 2 records).", out.splitlines()[0])

    def test_stats_names_the_setting_and_counts_what_sessions_described(self):
        code, out, _err = self.run_main(["stats"])
        stats = json.loads(out)
        self.assertEqual((code, stats["provider"]), (0, "none"))
        self.assertEqual(stats["enrichment"]["records"]["by_session"], 1)
        self.assertEqual(self.run_main(["stats"], **BACKGROUND)[0], 0)
        self.assertNotIn(KEY_A, out)


if __name__ == "__main__":
    unittest.main()
