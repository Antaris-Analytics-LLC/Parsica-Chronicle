"""The plan kind (store layout 16) and the generous auto prompt, ingest-3. The store moves to the current layout
from a layout 14 store and from main's layout 15, each exactly as main's code made it (helpers.rewind); the draft's
store once called 15 (the plan kind, no clear marks) is refused untouched, as is a move cut short (catalog.py). The
ingest prompt shows no stored records: the judge sorts repeats and updates in its own call (mirror.py). Preferences
the background work writes fade like its other records, and the conversation copies' search indexes are left as they
are at every start.

Stores are temporary folders only, and no model is called: the worker runs on the fake transport.
"""

import re
import sqlite3
import unittest
from datetime import timedelta
from pathlib import Path

from parsica_chronicle import mirror
from parsica_chronicle.config import load
from parsica_chronicle.engine.ranker import half_life, is_dormant
from parsica_chronicle.gates import normalize
from parsica_chronicle.hooks import hook_turn
from parsica_chronicle.store import RECORD_KINDS, SCHEMA_VERSION, Store, StoreError, utcnow
from parsica_chronicle.worker import Worker

from fakes import KEY_A, FakeTransport, by_job, judge_output
from helpers import BACKGROUND, TOKEN, make_config, make_ctx, ok, open_session, rewind, temp_store_path

UUID = "6c1d2e3f-4a5b-4c6d-8e9f-0a1b2c3d4e5f"
DEPENDENTS = ("SELECT type, name, sql FROM sqlite_master WHERE tbl_name = 'records'"
              " AND type IN ('index', 'trigger') ORDER BY name")


def payload(event, **fields):
    return {"session_id": UUID, "transcript_path": "/home/user/.claude/projects/x/transcript.jsonl",
            "cwd": "/home/user/website", "hook_event_name": event, **fields}


def record(store, text, kind="fact", subject="website", **fields):
    return store.insert_record(kind=kind, text=text, text_norm=normalize(text), source="stated", subject=subject,
                               **fields)


def seeded_store():
    """A store at the current layout with one record of each of the five older kinds, the decision pinned."""
    config = make_config()
    store = Store(config.db_path)
    for kind in ("fact", "decision", "anchor", "preference", "reference"):
        text = (f"CLAIM: the harbor lantern {kind} holds => OUTCOME: it held" if kind == "anchor"
                else f"The harbor lantern {kind} record for the website.")
        record(store, text, kind=kind, pinned=kind == "decision")
    failed = store.queue_job("enrich", "record:r_0123456789")
    store.fail_job(failed, "on purpose")
    return config, failed


def put_plans_in(conn):
    """The records table made again with the plan kind, every row kept; its indexes and triggers go with the old
    table, as in the move to layout 16."""
    sql = conn.execute("SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'records'").fetchone()[0]
    new = sql.replace(",'reference'))", ",'reference','plan'))")
    assert new != sql
    new = re.sub(r'\ACREATE TABLE "?records"?', "CREATE TABLE records_new", new, count=1)
    columns = ", ".join(r[1] for r in conn.execute("PRAGMA table_info(records)"))
    conn.execute(new)
    conn.execute(f"INSERT INTO records_new ({columns}) SELECT {columns} FROM records")
    conn.execute("DROP TABLE records")
    conn.execute("ALTER TABLE records_new RENAME TO records")
    conn.commit()


def take_clear_marks_out(conn):
    conn.execute("ALTER TABLE jobs DROP COLUMN cleared_at")
    conn.execute("ALTER TABLE jobs DROP COLUMN cleared_by")


class PlanKindTests(unittest.TestCase):
    def test_a_session_records_a_plan_and_search_finds_it_by_its_kind(self):
        self.assertIn("plan", RECORD_KINDS)
        ctx = make_ctx()
        sid = open_session(ctx)
        reply = ok(ctx, "memory_record", session=sid, kind="plan", source="stated", subject="website",
                   text="Move the website deploy to 03:00 UTC next week, the owner to do it.")
        self.assertIn("plan", reply)
        found = ok(ctx, "memory_search", session=sid, query="website deploy", kinds=["plan"])
        self.assertIn("Move the website deploy to 03:00 UTC", found)
        self.assertIn("plan", ok(ctx, "memory_search", session=sid, query="website deploy"))


class LayoutTests(unittest.TestCase):
    def assert_refused_untouched(self, path, words):
        """A start refuses the store, naming *words*, and writes nothing: the file is byte for byte as it was, and a
        write-ahead log the check's read-only look leaves is empty (catalog.py)."""
        before = Path(path).read_bytes()
        with self.assertRaises(StoreError) as caught:
            Store(path)
        self.assertIn(words, str(caught.exception))
        self.assertEqual(Path(path).read_bytes(), before)
        log = Path(str(path) + "-wal")
        self.assertEqual(log.stat().st_size if log.exists() else 0, 0)

    def assert_at_21(self, config, before, failed):
        Store(config.db_path)                    # a start: the move runs here when no start has run it yet
        conn = sqlite3.connect(config.db_path)
        try:
            self.assertEqual(conn.execute("SELECT value FROM meta WHERE key = 'schema_version'").fetchone()[0], "26")
            self.assertEqual(SCHEMA_VERSION, 26)
            self.assertEqual(conn.execute("SELECT * FROM records ORDER BY rid").fetchall(), before)
            self.assertIn("'plan'", conn.execute("SELECT sql FROM sqlite_master WHERE type = 'table'"
                                                 " AND name = 'records'").fetchone()[0])
            columns = {r[1] for r in conn.execute("PRAGMA table_info(jobs)")}
            self.assertTrue({"cleared_at", "cleared_by"} <= columns)
            conn.execute("INSERT INTO records_fts(records_fts) VALUES ('integrity-check')")      # the index still fits
            self.assertEqual(conn.execute("PRAGMA integrity_check").fetchone()[0], "ok")
        finally:
            conn.close()
        store = Store(config.db_path)
        self.assertEqual(store.failed_open()["count"], 1)                   # the failed job, still open
        self.assertEqual(store.get_job(failed)["state"], "failed")
        ctx = make_ctx(str(config.db_path.parent))
        sid = open_session(ctx)
        self.assertIn("harbor lantern fact record", ok(ctx, "memory_search", session=sid, query="harbor lantern"))
        plan = record(store, "Light the harbor lantern again in spring.", kind="plan")
        self.assertIn(plan, ok(ctx, "memory_search", session=sid, query="spring harbor"))   # the triggers are back
        with self.assertRaises(sqlite3.IntegrityError):                                    # and the indexes
            record(store, "Light the harbor lantern again in spring.", kind="fact")

    def test_mains_layout_15_store_takes_plans_and_keeps_every_record_as_it_was(self):
        config, failed = seeded_store()
        conn = sqlite3.connect(config.db_path)
        expected = conn.execute(DEPENDENTS).fetchall()
        self.assertEqual(sum(1 for row in expected if row[0] == "trigger"), 3)
        conn.close()
        rewind(config.db_path, 15)                              # main's layout 15, exactly
        conn = sqlite3.connect(config.db_path)
        with self.assertRaises(sqlite3.IntegrityError):         # main's layout 15 takes no plan
            conn.execute("INSERT INTO records (id, kind, text, text_norm, source, created_at)"
                         " VALUES ('r_0000000000', 'plan', 'x', 'x', 'stated', '2025-01-01')")
        conn.rollback()
        before = conn.execute("SELECT * FROM records ORDER BY rid").fetchall()
        conn.close()
        Store(config.db_path)
        conn = sqlite3.connect(config.db_path)
        # The indexes and triggers are back after this one opening: a second opening would make them again and
        # hide their loss, so this looks before anything else opens the store.
        self.assertEqual(conn.execute(DEPENDENTS).fetchall(), expected)
        conn.close()
        self.assert_at_21(config, before, failed)

    def test_the_drafts_layout_15_store_is_refused_untouched(self):
        """The draft of this change called its store 15 too: the plan kind, and no clear marks on jobs. Main's own
        line never made that store, so it is not layout 15's (catalog.py: each layout's
        catalog from main's own line only), and a start refuses it with nothing written."""
        config, _failed = seeded_store()
        rewind(config.db_path, 15)
        conn = sqlite3.connect(config.db_path)
        put_plans_in(conn)
        take_clear_marks_out(conn)
        conn.commit()
        conn.close()
        self.assert_refused_untouched(config.db_path, "the table jobs is not as layout 15 has it")

    def test_a_layout_14_store_moves_to_20_in_one_start(self):
        config, failed = seeded_store()
        rewind(config.db_path, 14)
        conn = sqlite3.connect(config.db_path)
        before = conn.execute("SELECT * FROM records ORDER BY rid").fetchall()
        conn.close()
        self.assert_at_21(config, before, failed)

    def test_a_move_cut_short_after_the_records_table_is_refused_untouched(self):
        """The records table was made again with the plan kind and its transaction committed, then the start
        stopped: the table's indexes and triggers are not there, and the layout still says 15. That is not layout
        15's catalog, so the next start refuses it with nothing written, and the copy taken before the move puts it
        back. It used to finish at the next start."""
        config, _failed = seeded_store()
        rewind(config.db_path, 15)
        conn = sqlite3.connect(config.db_path)
        put_plans_in(conn)                       # the table made again: its indexes and triggers went with the old one
        conn.close()
        conn = sqlite3.connect(config.db_path)
        self.assertEqual([row for row in conn.execute(DEPENDENTS).fetchall() if row[2] is not None], [])
        conn.close()
        self.assert_refused_untouched(config.db_path, "the table records is not as layout 15 has it")

    def test_a_records_table_it_does_not_know_is_refused(self):
        path = temp_store_path() + "/chronicle.db"
        Store(path)
        rewind(path, 15)
        conn = sqlite3.connect(path)
        sql = conn.execute("SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'records'").fetchone()[0]
        odd = sql.replace(",'reference'))", ",'reference','other'))")
        assert odd != sql
        odd = re.sub(r'\ACREATE TABLE "?records"?', "CREATE TABLE records_odd", odd, count=1)
        columns = ", ".join(r[1] for r in conn.execute("PRAGMA table_info(records)"))
        conn.execute(odd)
        conn.execute(f"INSERT INTO records_odd ({columns}) SELECT {columns} FROM records")
        conn.execute("DROP TABLE records")
        conn.execute("ALTER TABLE records_odd RENAME TO records")
        conn.commit()
        conn.close()
        self.assert_refused_untouched(path, "the table records is not as layout 15 has it")


class PromptTests(unittest.TestCase):
    def test_the_prompt_keeps_generously_names_every_kind_and_leaves_passing_status_out(self):
        self.assertEqual(mirror.INGEST_PROMPT_VERSION, "ingest-5")     # ingest-4 since the cap went, ingest-5 whole turns
        for needle in ("when in doubt, keep it", '"plan" (what is to be done)', "Under 400 characters",
                       "an agreed plan stays a plan until the turns show its outcome",
                       "passing status, which belongs to the checkpoint", "A turn marked as not to keep has no text"):
            self.assertIn(needle, mirror.INGEST_SYSTEM)
        self.assertNotIn("Records already in the store", mirror.INGEST_SYSTEM)       # the judge sees them instead
        self.assertNotIn(chr(0x2014), mirror.INGEST_SYSTEM)
        self.assertEqual(mirror.INGEST_KINDS, ("fact", "decision", "anchor", "preference", "reference", "plan"))
        items = mirror.INGEST_SCHEMA["properties"]["records"]["items"]
        self.assertEqual(items["required"], ["kind", "text"])
        self.assertEqual(items["properties"]["kind"]["enum"], list(mirror.INGEST_KINDS))

    def test_the_nearest_records_setting_is_gone(self):
        config = load({"CHRONICLE_STORE_PATH": temp_store_path(), "CHRONICLE_TOKENS": TOKEN,
                       "CHRONICLE_INGEST_NEAREST": "15"})                        # an old setting is read no more
        self.assertFalse(hasattr(config, "ingest_nearest"))


class WorkerTests(unittest.TestCase):
    def setUp(self):
        self.config = make_config(ANTHROPIC_API_KEY=KEY_A, **BACKGROUND)
        self.store = Store(self.config.db_path)
        self.deploy = record(self.store, "The website deploy runs at 02:00 UTC from the build box.")
        self.form = record(self.store, "The website contact form posts to /api/contact.")
        hook_turn(self.store, payload("UserPromptSubmit", prompt="When does the website deploy run now? We moved "
                                       "it to 03:00 UTC. The contact form still posts to /api/contact."),
                  background=True)
        hook_turn(self.store, payload("Stop", last_assistant_message="The website deploy now runs at 03:00 UTC."),
                  background=True)
        self.sent: list[str] = []
        self.transport = FakeTransport(default=by_job(ingest=self.answer, judge=self.judge))
        self.worker = Worker(self.store, self.config, self.transport, poll_seconds=0.05)
        self.addCleanup(self.worker.stop, 2)

    def answer(self, model, user):
        self.sent.append(user)
        return {"records": [
            {"kind": "fact", "text": "The website deploy runs at 03:00 UTC from the build box."},
            {"kind": "fact", "text": "Website contact form submissions go to the /api/contact endpoint."},
            {"kind": "plan", "text": "Move the website deploy back to 02:00 UTC after the holidays."},
            {"kind": "preference", "text": "The owner wants website deploys outside working hours."},
        ]}

    def judge(self, model, user):
        self.sent.append(user)
        return judge_output((1, "updates", self.deploy), (2, "stored", self.form))

    def test_the_stretch_is_written_generously_and_the_judge_sorts_it(self):
        self.store.queue_job("ingest", f"{UUID}:1-1")
        self.assertTrue(self.worker.run_once())
        ingest, judged = self.sent
        self.assertNotIn("Records already in the store", ingest)                 # no stored record in the prompt
        self.assertIn(mirror.JUDGE_MARK, judged)
        self.assertIn(f"   near {self.deploy} (fact, ", judged)

        written = {r["text"]: r for r in self.store.records_recent(limit=50)}
        newer = written["The website deploy runs at 03:00 UTC from the build box."]
        self.assertIsNone(newer["supersedes"])                                    # written on purpose: linked only
        links = [(l["kind"], l["to_id"], l["proposed_by"]) for l in self.store.links_for(newer["id"])
                 if l["from_id"] == newer["id"] and l["kind"] == "updates"]
        self.assertEqual(links, [("updates", self.deploy, "model")])

        repeat = written["Website contact form submissions go to the /api/contact endpoint."]
        self.assertEqual(repeat["refs"], [f"turns:{UUID}#1-1", f"repeats:{self.form}"])   # kept as its own record
        self.assertEqual(self.store.get_record(self.form)["sighting_count"], 2)

        plan = written["Move the website deploy back to 02:00 UTC after the holidays."]
        self.assertEqual((plan["kind"], plan["source"], plan["prompt_version"]), ("plan", "inferred", "ingest-5"))

        preference = written["The owner wants website deploys outside working hours."]
        self.assertEqual(half_life("record", preference), (30, "auto"))
        self.assertTrue(is_dormant("record", preference, utcnow() + timedelta(days=120)))


class FadingTests(unittest.TestCase):
    def test_only_a_preference_the_background_work_wrote_fades(self):
        stated = {"kind": "preference", "source": "stated", "tags": [], "created_at": "2025-01-01T00:00:00Z"}
        auto = {"kind": "preference", "source": "inferred", "tags": ["auto"], "created_at": "2025-01-01T00:00:00Z"}
        self.assertEqual(half_life("record", stated), (None, "a preference"))
        self.assertEqual(half_life("record", auto), (30, "auto"))
        self.assertFalse(is_dormant("record", stated, utcnow()))
        self.assertTrue(is_dormant("record", auto, utcnow()))


class OpeningTests(unittest.TestCase):
    def test_opening_a_store_again_leaves_the_turn_indexes_as_they_were(self):
        path = temp_store_path() + "/chronicle.db"
        Store(path)

        def structure():
            conn = sqlite3.connect(path)
            try:
                return [conn.execute(f"SELECT block FROM {index}_data WHERE id = 10").fetchone()
                        for index in ("turns_fts", "turns_archive_fts")]
            finally:
                conn.close()

        before = structure()
        Store(path)
        Store(path)
        self.assertEqual(structure(), before)              # the secure-delete setting is written once, not each start


if __name__ == "__main__":
    unittest.main()
