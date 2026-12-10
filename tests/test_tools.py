import re
import unittest
from pathlib import Path

from parsica_chronicle.store import PinWords
from parsica_chronicle.tools import INSTRUCTIONS, TOOL_SPECS

from helpers import as_surface, call, fail, make_ctx, ok, open_session, record_id, strip_trailer

ANCHOR = "CLAIM: event-bound checkpoints beat a turn count on Chat => OUTCOME: open"
README = Path(__file__).resolve().parent.parent / "docs" / "features-details.md"


class ToolSpecTests(unittest.TestCase):
    def test_eleven_tools_with_schemas(self):
        names = [t["name"] for t in TOOL_SPECS]
        self.assertEqual(names, [
            "memory_open", "journal_read", "journal_write", "memory_recent", "memory_search",
            "memory_record", "memory_link", "board_write", "subject_color", "memory_pin", "note_status",
        ])
        for spec in TOOL_SPECS:
            self.assertEqual(spec["inputSchema"]["type"], "object")
            self.assertTrue(spec["description"])
            self.assertNotIn(chr(0x2014), spec["description"])

    def test_the_page_tools_are_gone(self):
        ctx = make_ctx()
        for retired in ("memory_current_read", "memory_current_write"):      # retired in store layout 15
            text, is_error = call(ctx, retired, session=open_session(ctx), text="a page")
            self.assertTrue(is_error)
            self.assertIn("unknown tool", text)

    def test_unknown_tool_is_an_error_reply(self):
        text, is_error = call(make_ctx(), "memory_forget")
        self.assertTrue(is_error)
        self.assertIn("unknown tool", text)


class SessionTests(unittest.TestCase):
    def test_open_mints_and_resumes(self):
        ctx = make_ctx(surface="chat")
        sid = open_session(ctx)
        self.assertIn("(chat, no subject), new", ok(ctx, "memory_open"))
        again = ok(ctx, "memory_open", session=sid)
        self.assertIn(f"Session {sid} (chat, no subject), resumed", again)
        text = ok(ctx, "memory_open", session="s_zzzz")
        self.assertIn("is not in the store", text)

    def test_surface_argument_and_hint(self):
        ctx = make_ctx(surface=None)
        self.assertIn("(unknown, no subject), new", ok(ctx, "memory_open"))
        self.assertIn("(code, no subject), new", ok(ctx, "memory_open", surface="code"))

    def test_the_five_surfaces_by_word_or_name(self):
        ctx = make_ctx(surface=None)
        for given, word in (("GPT Work", "work"), ("work", "work"), ("chatgpt-work", "work"), ("Codex", "codex"),
                            ("GPT Chat", "chatgpt"), ("Claude Chat", "chat"), ("claude_code", "code"),
                            ("Desktop App", "desktop-app")):
            self.assertIn(f"({word}, no subject), new", ok(ctx, "memory_open", surface=given), given)

    def test_the_clients_own_name_decides_where_it_names_one_surface(self):
        self.assertIn("(codex, no subject), new", ok(make_ctx(surface="codex"), "memory_open", surface="code"))
        self.assertIn("(code, no subject), new", ok(make_ctx(surface="code"), "memory_open", surface="chat"))
        # Other names give a family, not a surface: the ChatGPT connector serves GPT Chat, GPT Work and Codex, and a
        # connector added on claude.ai serves Claude Code as well as Claude Chat. There the session's own word decides,
        # and with none the family's word stands.
        for hint, given, word in (("chatgpt", "work", "work"), ("chatgpt", "Codex", "codex"), ("chatgpt", None, "chatgpt"),
                                  ("chat", "code", "code"), ("chat", None, "chat")):
            args = {"surface": given} if given else {}
            self.assertIn(f"({word}, no subject), new", ok(make_ctx(surface=hint), "memory_open", **args), (hint, given))

    def test_a_session_opened_as_unknown_is_told_and_takes_the_first_surface_named(self):
        ctx = make_ctx(surface=None)
        first = ok(ctx, "memory_open")
        sid = re.search(r"Session (s_\w+) \(unknown", first).group(1)
        self.assertIn("Your surface is not known", first)
        self.assertIn(f'session="{sid}" and surface set to yours: codex (Codex)', first)
        again = ok(ctx, "memory_open", session=sid, surface="GPT Work")
        self.assertIn(f"Session {sid} (work, no subject), resumed", again)
        self.assertNotIn("Your surface is not known", again)
        later = ok(ctx, "memory_open", session=sid, surface="chat")            # a known surface never changes
        self.assertIn(f"Session {sid} (work, no subject), resumed", later)
        self.assertEqual(ctx.store.get_session(sid)["surface"], "work")

    def test_every_caller_is_told_the_five(self):
        spec = next(t for t in TOOL_SPECS if t["name"] == "memory_open")
        hint = spec["inputSchema"]["properties"]["surface"]["description"]
        for name in ("codex (Codex)", "chatgpt (GPT Chat)", "work (GPT Work)", "chat (Claude Chat)", "code (Claude Code)"):
            self.assertIn(name, hint)
        self.assertIn("surface set to where you are working (codex, chatgpt, work, chat or code)", INSTRUCTIONS)

    def test_trailer_on_every_reply(self):
        ctx = make_ctx()
        sid = open_session(ctx)
        for name, args in (
            ("memory_recent", {}), ("memory_search", {"query": "anything"}),
            ("memory_record", {"kind": "fact", "text": "a fact", "source": "stated"}),
            ("journal_write", {"kind": "note", "text": "a note"}),
            ("journal_read", {}),
        ):
            text = ok(ctx, name, session=sid, **args)
            self.assertRegex(text, rf"\njournal: .* · session {sid}$", name)
        text = ok(ctx, "memory_recent")
        self.assertIn("no session (call memory_open)", text)

    def test_trailer_counts_other_sessions(self):
        ctx = make_ctx()
        a = open_session(ctx)
        b = open_session(ctx)
        ok(ctx, "journal_write", session=b, kind="checkpoint", text="b did a thing")
        ok(ctx, "journal_write", session=b, kind="checkpoint", text="b did another thing")
        text = ok(ctx, "memory_recent", session=a)
        self.assertIn("no entries from this session yet · 2 new from other sessions", text)
        ok(ctx, "journal_read", session=a)
        text = ok(ctx, "memory_recent", session=a)
        self.assertIn("0 new from other sessions", text)
        ok(ctx, "journal_write", session=a, kind="note", text="a wrote")
        self.assertIn("last entry from this session just now", ok(ctx, "memory_recent", session=a))


class RecordTests(unittest.TestCase):
    def setUp(self):
        self.ctx = make_ctx()
        self.sid = open_session(self.ctx)

    def record(self, **args):
        args.setdefault("session", self.sid)
        return ok(self.ctx, "memory_record", **args)

    def test_source_is_required_with_no_default(self):
        text = fail(self.ctx, "memory_record", session=self.sid, kind="fact", text="no source")
        self.assertIn("source is required", text)
        self.assertIn("no default", text)
        text = fail(self.ctx, "memory_record", session=self.sid, kind="fact", text="x", source="guessed")
        self.assertIn("stated, verified or inferred", text)

    def test_kinds_are_the_five(self):
        for kind in ("fact", "decision", "preference", "reference"):
            self.assertIn(f"· {kind} ·", self.record(kind=kind, text=f"a {kind} line", source="stated"))
        self.assertIn("· anchor ·", self.record(kind="anchor", text=ANCHOR, source="inferred"))
        text = fail(self.ctx, "memory_record", session=self.sid, kind="lesson", text="x", source="stated")
        self.assertIn("kind must be one of", text)

    def test_anchor_shape_is_enforced(self):
        text = fail(self.ctx, "memory_record", session=self.sid, kind="anchor", text="we learned a thing", source="inferred")
        self.assertIn("CLAIM: ... => OUTCOME: ...", text)

    def test_text_is_flattened_to_one_line(self):
        text = self.record(kind="fact", text="line one\nline two\n\n   three", source="stated")
        rec = self.ctx.store.get_record(record_id(text))
        self.assertEqual(rec["text"], "line one line two three")

    def test_record_cap_rejects_not_truncates(self):
        long = "x" * 2001
        text = fail(self.ctx, "memory_record", session=self.sid, kind="fact", text=long, source="stated")
        self.assertIn("2,001 characters, the cap is 2,000 (1 over)", text)
        self.assertEqual(self.ctx.store.stats()["counts"]["records"], 0)

    def test_credentials_are_refused(self):
        secret = "sk-ant-api03-" + "Z" * 40
        text = fail(self.ctx, "memory_record", session=self.sid, kind="fact", text=f"the key is {secret}", source="stated")
        self.assertIn("looks like an Anthropic API key", text)
        self.assertEqual(self.ctx.store.stats()["counts"]["records"], 0)

    def test_duplicates_become_sightings(self):
        first = self.record(kind="fact", text="The dev site runs on AWS", source="stated")
        rid = record_id(first)
        again = self.record(kind="fact", text="the dev site runs on AWS.", source="stated")
        self.assertIn(f"already in the store as {rid} (the same text); its sighting count is now 2", again)
        near = self.record(kind="fact", text="The dev site runs on AWS today, under one Elastic IP, with Caddy ending TLS and the service on port 8000 behind it", source="stated")
        self.assertIn("stored", near)   # too different for the fuzzy gate
        self.assertEqual(self.ctx.store.stats()["counts"]["records"], 2)

    def test_pinned_and_subject_and_tags(self):
        code = as_surface(self.ctx, "code")                 # a pin is made from the session whose prompt asks for it
        sid = open_session(code)
        code.store.record_prompt(sid, "Pin it.")            # the user's words: the command is the whole message
        text = ok(code, "memory_record", session=sid, kind="preference", text="No browser automation, ever",
                  source="stated", subject="Storefront", tags=["#Guard", "rules", "guard"], pinned=True,
                  quote="pin it")
        rec = self.ctx.store.get_record(record_id(text))
        self.assertEqual(rec["subject"], "storefront")
        self.assertEqual(rec["tags"], ["guard", "rules"])
        self.assertEqual(rec["pinned"], 1)
        self.assertIn("pinned", text)

    def test_supersedes(self):
        old = record_id(self.record(kind="fact", text="the host is example.com", source="stated"))
        text = fail(self.ctx, "memory_record", session=self.sid, kind="fact", text="x", source="stated", supersedes="r_0123456789")
        self.assertIn("not in the store", text)
        new_text = self.record(kind="fact", text="the host is chronicle.example.com", source="stated", supersedes=old)
        new = record_id(new_text)
        self.assertIn(f"{old} is now superseded by {new}", new_text)
        recent = ok(self.ctx, "memory_recent", session=self.sid)
        self.assertIn(f"{new}  fact", recent)
        self.assertNotIn(f"{old}  fact", recent)          # the old record is gone; the new one names it
        self.assertIn(f"supersedes {old}", recent)
        search = ok(self.ctx, "memory_search", session=self.sid, query="host")
        self.assertIn(f"SUPERSEDED by {new}: kept for history, do not rely on it", search)

    def test_verified_without_refs_is_counted_not_refused_by_default(self):
        text = self.record(kind="fact", text="the unit file exists", source="verified")
        self.assertIn("verified with no refs (1 so far)", text)
        self.assertEqual(self.ctx.store.stats()["verified_without_refs"], 1)
        text = self.record(kind="fact", text="the Caddyfile exists", source="verified", refs=["deploy/Caddyfile"])
        self.assertNotIn("verified with no refs", text)

    def test_verified_requires_refs_when_configured(self):
        ctx = make_ctx(CHRONICLE_REQUIRE_REFS_ON_VERIFIED="true")
        sid = open_session(ctx)
        text = fail(ctx, "memory_record", session=sid, kind="fact", text="checked", source="verified")
        self.assertIn("needs refs", text)
        ok(ctx, "memory_record", session=sid, kind="fact", text="checked", source="verified", refs=["a path"])

    def test_write_without_session_is_served_and_tagged(self):
        text = ok(self.ctx, "memory_record", kind="fact", text="no session here", source="stated")
        self.assertIn("No session was given", text)
        rec = self.ctx.store.get_record(record_id(text))
        self.assertEqual(rec["session"], "unknown-chat")


class RecentAndSearchTests(unittest.TestCase):
    def setUp(self):
        self.ctx = make_ctx()
        self.sid = open_session(self.ctx)
        self.pinned = record_id(ok(self.ctx, "memory_record", session=self.sid, kind="preference",
                                   text="Plain and direct docs, no em dashes", source="stated", subject="style"))
        self.ctx.store.pin(self.pinned, pinned=True, project=None, words=PinWords(quote="Pin this one about docs."),
                           fields={"session": self.sid, "surface": "chat"})
        self.fact = record_id(ok(self.ctx, "memory_record", session=self.sid, kind="fact",
                                 text="Caddy ends TLS and renews its own certificate", source="verified",
                                 subject="chronicle", refs=["deploy/Caddyfile"], tags=["deploy"]))
        self.decision = record_id(ok(self.ctx, "memory_record", session=self.sid, kind="decision",
                                     text="Going with Starlette and no MCP SDK", source="stated",
                                     subject="chronicle"))

    def test_recent_pinned_first_with_headers(self):
        text = strip_trailer(ok(self.ctx, "memory_recent", session=self.sid))
        self.assertLess(text.index(self.pinned), text.index(self.decision))
        self.assertLess(text.index(self.decision), text.index(self.fact))
        self.assertRegex(text, rf"{self.fact}  fact · verified · chronicle · \d{{4}}-\d{{2}}-\d{{2}} · tags: deploy")
        self.assertIn("refs: deploy/Caddyfile", text)

    def test_recent_filters(self):
        text = ok(self.ctx, "memory_recent", session=self.sid, kinds=["decision"])
        self.assertIn(self.decision, text)
        self.assertNotIn(self.fact, text)
        text = ok(self.ctx, "memory_recent", session=self.sid, subject="style")
        self.assertIn(self.pinned, text)
        self.assertNotIn(self.decision, text)
        self.assertIn("unknown kinds: memory", fail(self.ctx, "memory_recent", session=self.sid, kinds=["memory"]))

    def written(self, record: str, when: str) -> None:
        with self.ctx.store.connect() as conn:
            conn.execute("UPDATE records SET created_at = ? WHERE id = ?", (when, record))

    def test_recent_since_narrows_both_lists_by_when_a_record_was_written(self):
        """memory_recent's since had no test before this one. It takes a date, a time or a span counted back from now,
        and narrows the pinned list and the newest alike, by when each record was written."""
        self.written(self.fact, "2026-03-01T09:00:00.000000Z")               # in the form the store writes a time

        def recent(**narrow):
            return strip_trailer(ok(self.ctx, "memory_recent", session=self.sid, **narrow))
        for since in ("2026-03-02", "2026-03-01T09:00:00.000001Z", "7d", "12h", "30m"):
            with self.subTest(since=since):
                text = recent(since=since)
                self.assertIn(self.pinned, text)
                self.assertIn(self.decision, text)
                self.assertNotIn(self.fact, text)
        for since in ("2026-03-01", "2026-03-01T09:00:00Z", "2025-01-01"):      # at its own time, it is in
            with self.subTest(since=since):
                self.assertIn(self.fact, recent(since=since))
        self.assertEqual(recent(), recent(since="2025-01-01"))                 # nothing is older: the same reply
        self.written(self.pinned, "2026-03-01T09:00:00.000000Z")               # a pinned record is narrowed too
        text = recent(since="7d")
        self.assertNotIn(self.pinned, text)
        self.assertIn(self.decision, text)
        self.assertIn(self.pinned, recent())
        nothing = recent(since="2999-01-01")
        for record in (self.pinned, self.fact, self.decision):
            self.assertNotIn(record, nothing)
        self.assertIn("no records match.", nothing)
        self.assertNotIn("no records yet.", nothing)
        self.assertIn(self.decision, recent(since="7d", kinds=["decision"], subject="chronicle"))   # with the others
        self.assertNotIn(self.decision, recent(since="7d", kinds=["fact"]))
        for bad in ("yesterday", "7 days", "2026-13-01", ""):
            with self.subTest(bad=bad):
                said = fail(self.ctx, "memory_recent", session=self.sid, since=bad) if bad else None
                if bad:
                    self.assertIn("since must be an ISO time (2026-01-15 or 2026-01-15T12:00:00Z) or a span like 7d, "
                                  "12h, 30m", said)
                else:
                    self.assertEqual(recent(since=bad), recent())             # an empty since is no since

    def test_search_hits_carry_headers_and_neighbors(self):
        text = ok(self.ctx, "memory_search", session=self.sid, query="Caddy certificate")
        self.assertIn("1 hit for 'Caddy certificate'", text)
        self.assertIn(f"{self.fact}  fact · verified · chronicle", text)
        self.assertIn(f"near {self.decision}:", text)

    def test_search_filters_are_enforced(self):
        text = ok(self.ctx, "memory_search", session=self.sid, query="Caddy Starlette", source="stated")
        self.assertIn(self.decision, text)
        self.assertNotIn(self.fact, text)
        text = ok(self.ctx, "memory_search", session=self.sid, query="Caddy Starlette", kinds=["fact"])
        self.assertIn(self.fact, text)
        self.assertNotIn(self.decision, text)
        text = ok(self.ctx, "memory_search", session=self.sid, query="Caddy Starlette", tags=["deploy"])
        self.assertIn(self.fact, text)
        self.assertNotIn(self.decision, text)
        text = ok(self.ctx, "memory_search", session=self.sid, query="Caddy Starlette", since="1h")
        self.assertIn("2 hits", text)
        text = ok(self.ctx, "memory_search", session=self.sid, query="Caddy Starlette", since="2099-01-01")
        self.assertIn("No hits", text)
        self.assertIn("with those filters", text)

    def test_search_includes_journal_unless_told_not_to(self):
        ok(self.ctx, "journal_write", session=self.sid, kind="checkpoint", text="decided: Caddy for TLS")
        text = ok(self.ctx, "memory_search", session=self.sid, query="Caddy")
        self.assertIn("checkpoint · session", text)
        text = ok(self.ctx, "memory_search", session=self.sid, query="Caddy", include_journal=False)
        self.assertNotIn("checkpoint · session", text)
        text = ok(self.ctx, "memory_search", session=self.sid, query="Caddy", kinds=["checkpoint"])
        self.assertIn("checkpoint · session", text)
        self.assertNotIn(self.fact, text)

    def test_zero_hits_show_nearest_subjects_and_tags(self):
        text = ok(self.ctx, "memory_search", session=self.sid, query="quantum teapots")
        self.assertIn("No hits for 'quantum teapots'", text)
        self.assertIn("Nearest subjects:", text)
        self.assertIn("chronicle (2)", text)
        self.assertIn("not that the thing is unknown", text)
        text = ok(self.ctx, "memory_search", session=self.sid, query="parsicl setup")
        self.assertIn("No hits", text)
        self.assertIn("Nearest subjects: chronicle (2)", text)

    def test_id_lookup(self):
        text = ok(self.ctx, "memory_search", session=self.sid, query=self.fact)
        self.assertTrue(strip_trailer(text).startswith(f"{self.fact}  fact · verified"))
        self.assertIn("nothing in the store has the id r_0000000000", ok(self.ctx, "memory_search", query="r_0000000000"))

    def test_search_turns_when_asked(self):
        self.ctx.store.insert_turn("s_code", 1, "please check the Caddyfile", "the Caddyfile has three lines")
        text = ok(self.ctx, "memory_search", session=self.sid, query="Caddyfile")
        self.assertNotIn("s_code#1", text)
        text = ok(self.ctx, "memory_search", session=self.sid, query="Caddyfile", include_turns=True)
        self.assertIn("s_code#1  turn", text)

    def test_bad_source_and_since(self):
        self.assertIn("source must be", fail(self.ctx, "memory_search", query="x", source="guessed"))
        self.assertIn("since must be", fail(self.ctx, "memory_search", query="x", since="yesterday"))


class JournalTests(unittest.TestCase):
    def setUp(self):
        self.ctx = make_ctx()
        self.sid = open_session(self.ctx)

    def test_kinds_and_caps(self):
        text = fail(self.ctx, "journal_write", session=self.sid, kind="diary", text="x")
        self.assertIn("checkpoint, handoff or note", text)
        text = fail(self.ctx, "journal_write", session=self.sid, kind="checkpoint", text="c" * 2001)
        self.assertIn("2,001 characters, the cap is 2,000 (1 over); nothing was written", text)
        text = fail(self.ctx, "journal_write", session=self.sid, kind="note", text="n" * 2500)
        self.assertIn("cap is 2,000", text)
        self.assertIn("handoff j_", ok(self.ctx, "journal_write", session=self.sid, kind="handoff", text="h" * 8000))
        text = fail(self.ctx, "journal_write", session=self.sid, kind="handoff", text="h" * 8001)
        self.assertIn("cap is 8,000", text)
        self.assertEqual(self.ctx.store.stats()["counts"]["journal"], 1)

    def test_credentials_refused_in_journal(self):
        text = fail(self.ctx, "journal_write", session=self.sid, kind="note", text="ghp_" + "k" * 36)
        self.assertIn("looks like a GitHub token", text)

    def test_notes_are_addressed(self):
        other = open_session(self.ctx)
        ok(self.ctx, "journal_write", session=self.sid, kind="note", text="for the other one", **{"for": other})
        ok(self.ctx, "journal_write", session=self.sid, kind="note", text="for everyone", **{"for": "all"})
        ok(self.ctx, "journal_write", session=self.sid, kind="note", text="for code only", **{"for": "code"})
        text = ok(self.ctx, "journal_read", session=other)
        self.assertIn("for the other one", text)
        self.assertIn("for everyone", text)
        self.assertNotIn("for code only", text)
        text = ok(self.ctx, "journal_read", session=other, for_me=False)
        self.assertNotIn("Notes for you", text)

    def test_read_shows_handoff_and_checkpoints_newest_first(self):
        ok(self.ctx, "journal_write", session=self.sid, kind="checkpoint", text="first checkpoint")
        ok(self.ctx, "journal_write", session=self.sid, kind="checkpoint", text="second checkpoint")
        ok(self.ctx, "journal_write", session=self.sid, kind="handoff", text="the handoff text")
        text = strip_trailer(ok(self.ctx, "journal_read", session=self.sid))
        self.assertIn("Latest handoff", text)
        self.assertLess(text.index("the handoff text"), text.index("second checkpoint"))
        self.assertLess(text.index("second checkpoint"), text.index("first checkpoint"))
        text = ok(self.ctx, "journal_read", session=self.sid, kinds=["handoff"])
        self.assertIn("the handoff text", text)
        self.assertNotIn("first checkpoint", text)
        text = ok(self.ctx, "journal_read", session=self.sid, limit=1)
        self.assertIn("second checkpoint", text)
        self.assertNotIn("first checkpoint", text)

    def test_open_shows_handoff_notes_checkpoints_pinned_recent(self):
        other = open_session(self.ctx)
        ok(self.ctx, "journal_write", session=other, kind="handoff", text="Seat 2 is out; next step is lib/config.js")
        ok(self.ctx, "journal_write", session=other, kind="note", text="watch the slow-input cap", **{"for": "all"})
        ok(self.ctx, "journal_write", session=other, kind="checkpoint", text="done: phase 1 scaffold")
        ok(self.ctx, "memory_record", session=other, kind="fact", text="pinned thing", source="stated", pinned=True)
        ok(self.ctx, "memory_record", session=other, kind="fact", text="recent thing", source="stated")
        text = strip_trailer(ok(self.ctx, "memory_open"))
        for needle in ("Latest handoff", "Seat 2 is out", "Notes for you", "watch the slow-input cap",
                       "Recent checkpoints, all sessions", "done: phase 1 scaffold", "Pinned\n  none yet.",
                       "pinned thing", "Recent records", "recent thing"):
            self.assertIn(needle, text)
        self.assertNotIn("current page", text)                      # the working page is retired (layout 15)
        self.assertLess(text.index("Latest handoff"), text.index("Notes for you"))
        self.assertLess(text.index("Pinned\n  none yet."), text.index("Recent records"))

    def test_where_a_note_a_session_wrote_shows_is_said_in_journal_reads_description_and_the_readme(self):
        """A note a session wrote is not under that session's own "Notes for you", nor among the checkpoints of a
        read without kinds, so a session that reads back what it just wrote sees nothing of it (as a real run on
        Fly.io showed). journal_read's description and the README say where it does show, and each of those places
        is checked here."""
        ok(self.ctx, "journal_write", session=self.sid, kind="checkpoint", text="a checkpoint it wrote")
        reply = ok(self.ctx, "journal_write", session=self.sid, kind="note", text="a note it wrote", **{"for": "all"})
        named = re.search(r"\bnote (j_[0-9a-f]{10}) written at ", reply)
        self.assertIsNotNone(named, reply)                                  # the reply gives the id it wrote
        plain = ok(self.ctx, "journal_read", session=self.sid)
        self.assertIn("a checkpoint it wrote", plain)
        self.assertNotIn("a note it wrote", plain)
        self.assertIn("a note it wrote", ok(self.ctx, "journal_read", session=self.sid, kinds=["note"]))
        self.assertIn("a note it wrote", ok(self.ctx, "journal_read", session=self.sid, kinds=["note"],
                                            session_filter=self.sid))
        alone = ok(self.ctx, "journal_read", session=self.sid, session_filter=self.sid)   # checkpoints only
        self.assertNotIn("a note it wrote", alone)
        self.assertIn("a note it wrote", ok(self.ctx, "memory_search", session=self.sid, query=named.group(1)))
        self.assertIn("a note it wrote", ok(self.ctx, "journal_read", session=open_session(self.ctx)))   # anyone else
        description = next(spec["description"] for spec in TOOL_SPECS if spec["name"] == "journal_read")
        self.assertIn('A note this session wrote is under neither "Notes for you" nor the checkpoints: read with kinds '
                      '["note"] to see it (session_filter narrows that to one session\'s), or memory_search its id, '
                      "which journal_write's reply gives.", " ".join(description.split()))
        row = next(line for line in README.read_text(encoding="utf-8").split("\n")
                   if line.startswith("| `journal_read`"))
        self.assertIn('A note a session wrote is not under its own "Notes for you", nor among the checkpoints: '
                      '`kinds: ["note"]` shows it (with `session_filter` for one session\'s notes alone), and so does '
                      "`memory_search` on the note's id, which `journal_write`'s reply gives.", row)


if __name__ == "__main__":
    unittest.main()
