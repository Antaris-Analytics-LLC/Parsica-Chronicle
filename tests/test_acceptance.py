"""The acceptance list, run against a store that is closed and
reopened between steps the way a service restart would.

    Record, restart, recent returns the record.
    A write followed by search and recent in the same process must not hang.
    Supersede demotes the old record in both search and recent.
    A source filter never returns a record of a different source.
"""

import gc
import threading
import unittest

from helpers import fail, make_ctx, ok, open_session, record_id, temp_store_path

# A hang is a call that does not finish: this long with none of the sequence's calls finishing fails the test. A slow
# computer may take longer than this over the whole sequence, which is not a hang.
STALL_SECONDS = 60


def restart(ctx):
    """A fresh context on the same store path: new Store, new engine, no shared handles."""
    path = str(ctx.config.store_path)
    del ctx
    gc.collect()
    return make_ctx(path)


class AcceptanceTests(unittest.TestCase):
    def test_record_survives_a_restart(self):
        ctx = make_ctx(temp_store_path())
        sid = open_session(ctx)
        rid = record_id(ok(ctx, "memory_record", session=sid, kind="fact", text="restart me", source="stated"))
        ctx = restart(ctx)
        self.assertIn(rid, ok(ctx, "memory_recent", session=sid))
        self.assertIn(rid, ok(ctx, "memory_search", session=sid, query="restart"))

    def test_write_then_search_then_recent_does_not_hang(self):
        """125 tool calls in a row. Each one finished is counted, and the test fails when STALL_SECONDS pass with
        none finishing: a hang, however fast or slow the computer is over the whole."""
        ctx = make_ctx(temp_store_path())
        sid = open_session(ctx)
        outcome, finished = {}, []

        nouns = ["Caddy", "uvicorn", "systemd", "SQLite", "FTS5", "the token", "the trailer", "the import",
                 "the page", "the journal", "the opener", "the hooks", "Haiku", "the ranker", "the backup",
                 "the restore", "the EIP", "Route 53", "the Caddyfile", "the unit file", "the env file",
                 "Secrets Manager", "the bucket", "the snapshot", "the README"]

        def work():
            for i, noun in enumerate(nouns):
                for name, args in (("memory_record", {"kind": "fact", "source": "stated",
                                                      "text": f"write {i}: {noun} is in place for phase 1"}),
                                   ("memory_search", {"query": "Caddy TLS"}),
                                   ("memory_recent", {}),
                                   ("journal_write", {"kind": "checkpoint", "text": f"checkpoint {i}"}),
                                   ("journal_read", {})):
                    ok(ctx, name, session=sid, **args)
                    finished.append(name)
            outcome["done"] = True

        worker = threading.Thread(target=work, daemon=True)
        worker.start()
        seen = -1
        while worker.is_alive() and len(finished) != seen:         # until a whole STALL_SECONDS passes with none
            seen = len(finished)
            worker.join(timeout=STALL_SECONDS)
        self.assertTrue(outcome.get("done"),
                        f"the write, search, recent sequence hung after {len(finished)} of 125 calls")
        self.assertEqual(len(finished), 125)
        self.assertEqual(ctx.store.stats()["counts"]["records"], 25)

    def test_supersede_demotes_in_search_and_recent(self):
        ctx = make_ctx(temp_store_path())
        sid = open_session(ctx)
        old = record_id(ok(ctx, "memory_record", session=sid, kind="fact", text="the hostname is example.com", source="stated"))
        new = record_id(ok(ctx, "memory_record", session=sid, kind="fact", text="the hostname is chronicle.example.com",
                           source="stated", supersedes=old))
        ctx = restart(ctx)
        recent = ok(ctx, "memory_recent", session=sid)
        self.assertIn(f"{new}  fact", recent)
        self.assertNotIn(f"{old}  fact", recent)
        search = ok(ctx, "memory_search", session=sid, query="hostname")
        self.assertIn(f"{new}  fact", search)
        self.assertIn(f"{old}  fact", search)
        self.assertIn(f"SUPERSEDED by {new}: kept for history, do not rely on it", search)
        self.assertNotIn(f"{old}  fact", ok(ctx, "memory_open", session=sid))

    def test_source_filter_never_leaks_another_source(self):
        ctx = make_ctx(temp_store_path())
        sid = open_session(ctx)
        ids = {}
        for source in ("stated", "verified", "inferred"):
            ids[source] = record_id(ok(ctx, "memory_record", session=sid, kind="fact",
                                       text=f"the deploy note from a {source} source about Caddy", source=source,
                                       refs=["deploy/Caddyfile"] if source == "verified" else None))
        for source in ("stated", "verified", "inferred"):
            text = ok(ctx, "memory_search", session=sid, query="deploy note Caddy", source=source)
            self.assertIn(ids[source], text)
            for other, rid in ids.items():
                if other != source:
                    self.assertNotIn(rid, text, f"{other} leaked into a {source} search")


if __name__ == "__main__":
    unittest.main()
