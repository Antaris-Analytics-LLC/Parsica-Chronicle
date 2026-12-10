"""Transport sessions kept in the store (store layout 26). The id a client is given at initialize (its Mcp-Session-Id)
is kept in the store with the name and version the client gave there, so a restart or an update of the service forgets
none of them: a client that keeps its id through one still tells the server which client it is, and so which surface its
calls come from (the surface hint). Nothing is deleted: DELETE /mcp marks a transport session ended, and an ended id is
served as one the server never gave. Temporary folders only; no model is called."""

import json
import re
import sqlite3
import threading
import time
import unicodedata
import unittest
from contextlib import closing, contextmanager
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

from starlette.testclient import TestClient

from parsica_chronicle import store as store_module
from parsica_chronicle.app import create_app
from parsica_chronicle.gates import looks_like_credential
from parsica_chronicle.mcp_http import LATEST_PROTOCOL, TransportSession, surface_from_client
from parsica_chronicle.store import SCHEMA_VERSION, Store, StoreError, iso

from helpers import TOKEN, make_config, make_ctx, ok, open_session, record_id, rewind

ROOT = Path(__file__).resolve().parent.parent
CLAUDE_CODE = ("claude-code", "2.1.336")


def rpc(method, params=None, msg_id=1):
    body = {"jsonrpc": "2.0", "id": msg_id, "method": method}
    if params is not None:
        body["params"] = params
    return body


def read_back(shown):
    """A kept name read back: each escape taken back to the one character it shows."""
    singles = {"\\": "\\", "n": "\n", "r": "\r", "t": "\t"}
    return re.sub(r"\\(\\|n|r|t|x[0-9a-f]{2}|u[0-9a-f]{4}|U[0-9a-f]{8})",
                  lambda match: singles.get(match.group(1)) or chr(int(match.group(1)[1:], 16)), shown)


class KeptCase(unittest.TestCase):
    def setUp(self):
        self.config = make_config()
        self.auth = {"Authorization": f"Bearer {TOKEN}"}
        self.client = self.start()

    def start(self):
        """The service started, or started again, on the same store: a restart, or an update."""
        return TestClient(create_app(self.config))

    def initialize(self, client, name=CLAUDE_CODE[0], version=CLAUDE_CODE[1], protocol="2025-06-18"):
        response = client.post("/mcp", headers=self.auth, json=rpc("initialize", {
            "protocolVersion": protocol, "capabilities": {}, "clientInfo": {"name": name, "version": version}}))
        self.assertEqual(response.status_code, 200)
        return response.headers["mcp-session-id"]

    def tool(self, client, transport, name, **arguments):
        """One tool call on the connection *transport* names; None sends no Mcp-Session-Id at all."""
        headers = {**self.auth, "Mcp-Session-Id": transport} if transport is not None else self.auth
        response = client.post("/mcp", headers=headers, json=rpc("tools/call", {"name": name, "arguments": arguments}))
        result = response.json()["result"]
        return result["content"][0]["text"], result["isError"]

    def opened_as(self, client, transport):
        """The surface a new session is opened as when it says it is a chat seat: the client's own name decides,
        where the server still knows it, and the session's word where it does not (tools._surface_for)."""
        text, error = self.tool(client, transport, "memory_open", surface="chat")
        self.assertFalse(error, text)
        return re.search(r"Session s_[a-z0-9]+ \(([a-z]+),", text).group(1)

    def rows(self):
        with closing(sqlite3.connect(self.config.db_path)) as conn:
            conn.row_factory = sqlite3.Row
            return [dict(row) for row in conn.execute("SELECT * FROM transport_sessions ORDER BY tid")]


class RestartTests(KeptCase):
    def test_a_restart_forgets_no_clients_name(self):
        transport = self.initialize(self.client)
        self.assertEqual(self.opened_as(self.client, transport), "code")
        for _ in range(2):                                   # two restarts, one after the other
            self.client = self.start()
            self.assertEqual(self.opened_as(self.client, transport), "code")

    def test_a_pin_after_a_restart_is_held_against_the_session_it_names(self):
        """A Claude Code seat connected before a restart could not pin after it, since the server no longer knew its
        client's name."""
        transport = self.initialize(self.client)
        text, error = self.tool(self.client, transport, "memory_open", subject="website")
        session = re.search(r"Session (s_[a-z0-9]+)", text).group(1)
        text, error = self.tool(self.client, transport, "memory_record", session=session, kind="decision",
                                source="stated", text="Website deploys run at 03:00 UTC.", subject="website")
        self.assertFalse(error, text)
        record = record_id(text)
        store = Store(self.config.db_path)
        store.record_prompt(session, "Pin it.")
        self.client = self.start()
        text, error = self.tool(self.client, "t_" + "0" * 24, "memory_pin", session=session, id=record,
                                quote="Pin it.")
        self.assertTrue(error, text)                         # an id never given still names no client
        self.assertFalse(store.get_record(record)["pinned"])
        text, error = self.tool(self.client, transport, "memory_pin", session=session, id=record, quote="Pin it.")
        self.assertFalse(error, text)
        self.assertTrue(store.get_record(record)["pinned"])

    def test_an_id_unused_for_days_still_names_its_client(self):
        """Nothing runs out: the transport sessions in memory were swept a day after they were last used, and a
        connector that holds its id longer than that lost its name with them."""
        transport = self.initialize(self.client)
        long_ago = "2000-01-01T00:00:00.000000Z"
        with closing(sqlite3.connect(self.config.db_path)) as conn, conn:
            conn.execute("UPDATE transport_sessions SET created_at = ?, last_seen = ?", (long_ago, long_ago))
        self.client = self.start()
        self.assertEqual(self.opened_as(self.client, transport), "code")
        [row] = self.rows()
        self.assertEqual(row["created_at"], long_ago)
        self.assertGreater(row["last_seen"], long_ago)

    def test_each_initialize_is_a_transport_session_of_its_own(self):
        first = self.initialize(self.client)
        second = self.initialize(self.client, name="codex-mcp-client", version="0.9", protocol="2025-03-26")
        self.assertNotEqual(first, second)
        self.client = self.start()
        self.assertEqual((self.opened_as(self.client, first), self.opened_as(self.client, second)),
                         ("code", "codex"))
        self.assertEqual([(r["id"], r["client_name"], r["client_version"], r["protocol"], r["ended_at"])
                          for r in self.rows()],
                         [(first, *CLAUDE_CODE, "2025-06-18", None), (second, "codex-mcp-client", "0.9", "2025-03-26",
                                                                       None)])

    def test_the_protocol_kept_is_the_one_the_server_answered(self):
        self.initialize(self.client, protocol="1999-01-01")
        [row] = self.rows()
        self.assertEqual(row["protocol"], LATEST_PROTOCOL)

    def test_an_id_is_t_and_24_hex_digits_and_each_one_is_new(self):
        """No test held the id's length before this one. Twelve random bytes, so an id cannot be guessed, and no client
        takes another's surface by guessing its id."""
        given = [self.initialize(self.client) for _ in range(3)]
        for transport in given:
            self.assertRegex(transport, r"\At_[0-9a-f]{24}\Z")
        self.assertEqual(len(set(given)), 3)
        self.assertEqual([row["id"] for row in self.rows()], given)


class EndedTests(KeptCase):
    def test_delete_marks_a_transport_session_ended_and_keeps_it(self):
        transport = self.initialize(self.client)
        response = self.client.delete("/mcp", headers={**self.auth, "Mcp-Session-Id": transport})
        self.assertEqual(response.status_code, 204)
        [row] = self.rows()
        self.assertEqual((row["id"], row["client_name"], row["client_version"]), (transport, *CLAUDE_CODE))
        ended = row["ended_at"]
        self.assertIsNotNone(ended)
        self.assertGreaterEqual(ended, row["created_at"])
        # Served as an id the server never gave, before a restart and after one: the session's own word decides.
        self.assertEqual(self.opened_as(self.client, transport), "chat")
        self.client = self.start()
        self.assertEqual(self.opened_as(self.client, transport), "chat")
        # A second DELETE changes nothing: the transport session keeps the time it ended.
        self.assertEqual(self.client.delete("/mcp", headers={**self.auth, "Mcp-Session-Id": transport}).status_code,
                         204)
        self.assertEqual([r["ended_at"] for r in self.rows()], [ended])

    def test_an_id_never_given_is_served_all_the_same_and_nothing_is_kept_for_it(self):
        for unknown in ("t_" + "0" * 24, "t_forgotten", "x" * 300):
            with self.subTest(unknown=unknown[:12]):
                self.assertEqual(self.opened_as(self.client, unknown), "chat")
                response = self.client.delete("/mcp", headers={**self.auth, "Mcp-Session-Id": unknown})
                self.assertEqual(response.status_code, 204)
        self.assertEqual(self.rows(), [])

    def test_a_delete_without_the_token_ends_nothing(self):
        transport = self.initialize(self.client)
        response = self.client.delete("/mcp", headers={"Mcp-Session-Id": transport})
        self.assertEqual(response.status_code, 401)
        self.assertEqual([r["ended_at"] for r in self.rows()], [None])
        self.assertEqual(self.opened_as(self.client, transport), "code")

    def test_a_second_delete_that_races_in_keeps_the_first_end_time(self):
        """Before this test, nothing held that an ended transport session keeps the time it first ended when a second
        DELETE races in. Two services on one store: the second's DELETE looks, and finds the transport session open,
        just before the first's ends it. The second's end is written after the first's, and leaves the first's time as
        it is."""
        transport = self.initialize(self.client)
        first, second = Store(self.config.db_path), Store(self.config.db_path)
        look = second.connect
        raced = []

        @contextmanager
        def the_first_ends_it_once_the_second_has_looked():
            with look() as conn:
                yield conn
            if not raced:
                raced.append(transport)
                first.end_transport(transport)

        at = datetime.fromisoformat("2026-12-04T09:00:00+00:00")
        with mock.patch.object(second, "connect", the_first_ends_it_once_the_second_has_looked), \
                mock.patch("parsica_chronicle.store.utcnow", side_effect=[at, at + timedelta(seconds=1)]) as clock:
            second.end_transport(transport)
        self.assertEqual((raced, clock.call_count), ([transport], 2))     # the first's end, then the second's
        self.assertEqual([row["ended_at"] for row in self.rows()], [iso(at)])


class SeenTests(KeptCase):
    def ping(self, transport):
        response = self.client.post("/mcp", headers={**self.auth, "Mcp-Session-Id": transport}, json=rpc("ping"))
        self.assertEqual(response.json(), {"jsonrpc": "2.0", "id": 1, "result": {}})

    def test_last_seen_is_written_at_most_once_a_minute(self):
        transport = self.initialize(self.client)
        [row] = self.rows()
        given = datetime.fromisoformat(row["last_seen"].replace("Z", "+00:00"))
        self.assertEqual(row["created_at"], row["last_seen"])
        with mock.patch("parsica_chronicle.store.utcnow", return_value=given + timedelta(seconds=59)):
            self.ping(transport)
        self.assertEqual(self.rows()[0]["last_seen"], row["last_seen"])
        later = given + timedelta(seconds=61)
        with mock.patch("parsica_chronicle.store.utcnow", return_value=later):
            self.ping(transport)
        self.assertEqual(self.rows()[0]["last_seen"], iso(later))
        with mock.patch("parsica_chronicle.store.utcnow", return_value=later + timedelta(seconds=30)):
            self.ping(transport)
        self.assertEqual(self.rows()[0]["last_seen"], iso(later))
        self.assertEqual(self.rows()[0]["created_at"], row["created_at"])

    def held(self):
        """Another writer in the middle of a write: the store's write lock, held."""
        conn = sqlite3.connect(self.config.db_path, isolation_level=None)
        conn.execute("BEGIN IMMEDIATE")
        return conn

    def test_another_writer_holds_no_call_up_over_last_seen(self):
        """Moving last_seen is the server's own note, not the call's. When another writer holds the store it waits
        the quarter second a seen stamp waits (Store.SEEN_WAIT_MS), no sooner and not much later, and is then left
        for a later call: the call is served, its client still named, and the next call moves it."""
        self.assertEqual(Store.SEEN_WAIT_MS, 250)
        transport = self.initialize(self.client)
        [row] = self.rows()
        later = datetime.fromisoformat(row["last_seen"].replace("Z", "+00:00")) + timedelta(minutes=2)
        store = Store(self.config.db_path)
        with mock.patch("parsica_chronicle.store.utcnow", return_value=later):
            writer = self.held()
            try:
                began = time.monotonic()
                self.ping(transport)                                    # the call, through the service
                kept = store.transport(transport)                       # and the store's own answer
                waited = time.monotonic() - began
            finally:
                writer.execute("ROLLBACK")
                writer.close()
            self.assertEqual(kept["client_name"], CLAUDE_CODE[0])
            self.assertEqual(self.rows()[0]["last_seen"], row["last_seen"])     # left for a later call
            self.assertGreaterEqual(waited, 0.4)                                # each of the two waited for the writer
            self.assertLess(waited, 1.5)                                        # a quarter second each, not more
            self.ping(transport)
        self.assertEqual(self.rows()[0]["last_seen"], iso(later))

    def test_an_ended_transport_session_is_not_seen_again(self):
        transport = self.initialize(self.client)
        self.client.delete("/mcp", headers={**self.auth, "Mcp-Session-Id": transport})
        [row] = self.rows()
        with mock.patch("parsica_chronicle.store.utcnow", return_value=datetime.fromisoformat(
                row["last_seen"].replace("Z", "+00:00")) + timedelta(hours=1)):
            self.ping(transport)
        self.assertEqual(self.rows(), [row])


class GateTests(KeptCase):
    def test_a_client_name_or_version_that_holds_a_credential_is_not_kept(self):
        with self.assertLogs("parsica_chronicle.mcp", "INFO") as logs:
            named = self.initialize(self.client, name="claude-code " + TOKEN)
            versioned = self.initialize(self.client, version="2.1." + TOKEN)
        self.assertEqual([(r["id"], r["client_name"], r["client_version"]) for r in self.rows()],
                         [(named, None, CLAUDE_CODE[1]), (versioned, CLAUDE_CODE[0], None)])
        self.assertNotIn(TOKEN, "\n".join(logs.output))
        for path in (self.config.db_path, Path(str(self.config.db_path) + "-wal")):
            if path.exists():
                self.assertNotIn(TOKEN.encode(), path.read_bytes())
        # The name not kept names no client, so the session's own word decides.
        self.assertEqual(self.opened_as(self.start(), named), "chat")
        self.assertEqual(self.opened_as(self.start(), versioned), "code")

    def test_the_initialize_line_has_one_space_where_no_version_was_given_or_kept(self):
        """A client that gave no version, or one the gate left out, had two spaces between its name and the protocol on
        the initialize line."""
        with self.assertLogs("parsica_chronicle.mcp", "INFO") as logs:
            self.initialize(self.client, version=None)
            self.initialize(self.client, version="2.1." + TOKEN)
            self.initialize(self.client, name=None, version=None)
            self.initialize(self.client)
        lines = [line.split(":", 2)[2] for line in logs.output if ":initialize from " in line]
        self.assertEqual([line.split(" (protocol ")[0] for line in lines],
                         ["initialize from claude-code", "initialize from claude-code",
                          "initialize from unnamed client", f"initialize from claude-code {CLAUDE_CODE[1]}"])
        self.assertEqual([line for line in lines if "  " in line], [])

    def test_the_gate_sees_the_whole_name_and_version_not_only_the_part_kept(self):
        # The token begins at character 190 of each, so the first 200 hold only its first ten characters.
        name, version = "claude-code-" + "n" * 178 + TOKEN, "2.1." + "1" * 186 + TOKEN
        self.assertNotIn(TOKEN, name[:200] + version[:200])
        transport = self.initialize(self.client, name=name, version=version)
        self.assertEqual([(r["id"], r["client_name"], r["client_version"]) for r in self.rows()],
                         [(transport, None, None)])

    def test_the_gate_sees_a_name_as_it_would_be_kept(self):
        """A name is kept made visible, so the gate sees it so too. A line break hides this password assignment from the
        gate in the raw name, and its escape shows it (a fixture assembled from parts)."""
        name = "claude-code " + "pass" + "word=ab" + "\n" + "cdefgh"
        self.assertIsNone(looks_like_credential(name))
        self.assertIsNotNone(looks_like_credential("claude-code " + "pass" + "word=ab" + "\\n" + "cdefgh"))
        with self.assertLogs("parsica_chronicle.mcp", "INFO") as logs:
            transport = self.initialize(self.client, name=name)
        self.assertEqual([(row["id"], row["client_name"]) for row in self.rows()], [(transport, None)])
        self.assertNotIn("cdefgh", "\n".join(logs.output))

    def test_a_long_name_or_version_is_kept_to_its_first_200_characters(self):
        self.initialize(self.client, name="claude-code-" + "n" * 300, version="2." + "1" * 300)
        [row] = self.rows()
        self.assertEqual((row["client_name"], row["client_version"]),
                         (("claude-code-" + "n" * 300)[:200], ("2." + "1" * 300)[:200]))


class VisibleTests(KeptCase):
    """A client's name, and its version, is kept and written in a visible, escaped form. A line break, any other control
    character and a lone surrogate each show as an escape, and a backslash shows as two, so one name is always one line
    in the log and in the store, nothing in it is dropped, and initialize answers."""

    FORGED = "INFO:parsica_chronicle.mcp:tool memory_pin session=s_forged ok in 1 ms (client claude-code)"

    def initialize_as(self, name, version=CLAUDE_CODE[1]):
        """initialize with the body written in JSON's own escapes, the only way a lone surrogate can be sent."""
        body = rpc("initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                                  "clientInfo": {"name": name, "version": version}})
        response = self.client.post("/mcp", headers={**self.auth, "Content-Type": "application/json"},
                                    content=json.dumps(body))
        self.assertEqual(response.status_code, 200)
        self.assertIn("result", response.json())
        return response.headers["mcp-session-id"]

    def assertOneLineEach(self, logs):
        for record in logs.records:
            message = record.getMessage()
            self.assertEqual(message.splitlines(), [message])

    def test_a_name_with_a_line_break_is_one_line_in_the_log_and_in_the_store(self):
        """A name with a line break was kept and written as given on every tool line, and one name put a whole forged
        tool line in the log."""
        with self.assertLogs("parsica_chronicle.mcp", "INFO") as logs:
            transport = self.initialize_as("claude-code\n" + self.FORGED, "2.1\r\n" + self.FORGED)
            self.client.post("/mcp", headers={**self.auth, "Mcp-Session-Id": transport},
                             json={"jsonrpc": "2.0", "method": "notifications/initialized"})
            text, error = self.tool(self.client, transport, "memory_open")
            self.assertFalse(error, text)
        name, version = "claude-code\\n" + self.FORGED, "2.1\\r\\n" + self.FORGED
        [row] = self.rows()
        self.assertEqual((row["client_name"], row["client_version"]), (name, version))
        self.assertOneLineEach(logs)
        tool_lines = [line for line in logs.output if line.startswith("INFO:parsica_chronicle.mcp:tool ")]
        self.assertEqual(len(tool_lines), 1)                      # the call's own line, and no forged one
        self.assertTrue(tool_lines[0].endswith(f" ms (client {name})"), tool_lines[0])
        self.assertIn(f"INFO:parsica_chronicle.mcp:initialize from {name} {version} (protocol", logs.output[0])
        self.assertIn(f"INFO:parsica_chronicle.mcp:client initialized ({name})", logs.output)
        self.assertEqual(self.opened_as(self.client, transport), "code")         # the name still places the call

    def test_each_control_character_and_a_lone_surrogate_shows_as_an_escape(self):
        cases = (("tab\tname", "tab\\tname"), ("nul\x00", "nul\\x00"), ("esc\x1b[31mred", "esc\\x1b[31mred"),
                 ("del\x7f", "del\\x7f"), ("next\x85line", "next\\x85line"), ("vt\x0bff\x0c", "vt\\x0bff\\x0c"),
                 ("seps\u2028\u2029", "seps\\u2028\\u2029"), ("lone\ud800", "lone\\ud800"),
                 ("low\udfff end", "low\\udfff end"), ("back\\slash \\n", "back\\\\slash \\\\n"),
                 ("café, 中文 and 😀 as given", "café, 中文 and 😀 as given"))
        for given, shown in cases:
            with self.subTest(shown=shown):
                with self.assertLogs("parsica_chronicle.mcp", "INFO") as logs:
                    transport = self.initialize_as("claude-code " + given, "2." + given)
                [row] = [row for row in self.rows() if row["id"] == transport]
                self.assertEqual((row["client_name"], row["client_version"]), ("claude-code " + shown, "2." + shown))
                self.assertEqual(read_back(row["client_name"]), "claude-code " + given)     # nothing dropped
                self.assertOneLineEach(logs)
                self.assertEqual(self.opened_as(self.client, transport), "code")

    def test_a_lone_surrogate_in_a_name_or_a_version_still_answers_initialize(self):
        """The store could not write a lone surrogate, so initialize failed (-32603) where main answered."""
        for name, version in (("claude-code\ud800", "2.1"), ("claude-code", "2.1\udc00")):
            with self.subTest(name=name.encode("unicode_escape"), version=version.encode("unicode_escape")):
                transport = self.initialize_as(name, version)
                self.assertEqual(self.opened_as(self.client, transport), "code")

    def test_a_name_is_cut_to_its_first_200_characters_and_then_escaped_whole(self):
        given = "claude-code" + "\n" * 300
        self.initialize_as(given)
        [row] = self.rows()
        self.assertEqual(row["client_name"], "claude-code" + "\\n" * 189)
        self.assertEqual(read_back(row["client_name"]), given[:200])


    def test_each_character_a_person_cannot_see_shows_as_an_escape(self):
        """Format characters, such as the zero width ones and the marks that turn text right to left, were kept as
        given, though the docstring said nothing unseen was. Now each character Python does not count as printable shows
        as an escape (Unicode's Other categories, and its Separators but the plain space), and so does each one Unicode
        calls default ignorable, and each of the two blank symbols. A character past the basic plane shows as \\U and
        eight hex digits."""
        unseen = {
            "zero width space": 0x200B, "zero width non-joiner": 0x200C, "zero width joiner": 0x200D,
            "left-to-right mark": 0x200E, "right-to-left mark": 0x200F, "Arabic letter mark": 0x061C,
            "left-to-right embedding": 0x202A, "right-to-left embedding": 0x202B, "pop directional formatting": 0x202C,
            "left-to-right override": 0x202D, "right-to-left override": 0x202E, "word joiner": 0x2060,
            "invisible times": 0x2062, "left-to-right isolate": 0x2066, "right-to-left isolate": 0x2067,
            "first strong isolate": 0x2068, "pop directional isolate": 0x2069, "byte order mark": 0xFEFF,
            "soft hyphen": 0x00AD, "Mongolian vowel separator": 0x180E, "interlinear annotation anchor": 0xFFF9,
            "shorthand format letter overlap": 0x1BCA0, "musical symbol begin beam": 0x1D173, "language tag": 0xE0001,
            "tag latin small letter a": 0xE0061, "cancel tag": 0xE007F,
            "no-break space": 0x00A0, "en quad": 0x2000, "hair space": 0x200A, "narrow no-break space": 0x202F,
            "medium mathematical space": 0x205F, "ideographic space": 0x3000, "Ogham space mark": 0x1680,
            "private use": 0xE000, "supplementary private use": 0xF0000, "unassigned": 0x0378,
            "noncharacter": 0xFFFF, "noncharacter in the Arabic block": 0xFDD0,
            "combining grapheme joiner": 0x034F, "Hangul choseong filler": 0x115F, "Hangul jungseong filler": 0x1160,
            "Khmer vowel inherent aq": 0x17B4, "Khmer vowel inherent aa": 0x17B5,
            "Mongolian free variation selector one": 0x180B, "Mongolian free variation selector four": 0x180F,
            "Hangul filler": 0x3164, "variation selector 1": 0xFE00, "variation selector 16": 0xFE0F,
            "halfwidth Hangul filler": 0xFFA0, "variation selector 17": 0xE0100, "variation selector 256": 0xE01EF,
            "Braille pattern blank": 0x2800, "musical symbol null notehead": 0x1D159,
        }
        for what, code in unseen.items():
            char = chr(code)
            shown = f"\\x{code:02x}" if code < 0x100 else f"\\u{code:04x}" if code < 0x10000 else f"\\U{code:08x}"
            with self.subTest(what):
                kept = store_module.visible(f"claude-code {char} 2.1")
                self.assertEqual(kept, f"claude-code {shown} 2.1")
                self.assertEqual(read_back(kept), f"claude-code {char} 2.1")               # nothing dropped
        # Through initialize, into the store and the log: a name that would read backwards, and a version with
        # an isolate in it.
        name = "claude-code" + chr(0x202E) + "edoc" + chr(0x200B) + chr(0xFEFF)
        version = "2.1" + chr(0x2066) + "x" + chr(0x2069)
        with self.assertLogs("parsica_chronicle.mcp", "INFO") as logs:
            transport = self.initialize_as(name, version)
        [row] = self.rows()
        self.assertEqual((row["client_name"], row["client_version"]),
                         ("claude-code\\u202eedoc\\u200b\\ufeff", "2.1\\u2066x\\u2069"))
        self.assertEqual((read_back(row["client_name"]), read_back(row["client_version"])), (name, version))
        self.assertOneLineEach(logs)
        self.assertIn("initialize from claude-code\\u202eedoc\\u200b\\ufeff 2.1\\u2066x\\u2069 (protocol",
                      logs.output[0])
        self.assertEqual(self.opened_as(self.client, transport), "code")

    def test_what_a_person_can_see_is_kept_as_given(self):
        """Letters of every script, marks that sit on them, emoji and their modifiers, and the plain space are kept
        as given."""
        seen = ("caf" + chr(0xE9), "e" + chr(0x301), chr(0x4E2D) + chr(0x6587),               # cafe, a mark, Chinese
                chr(0x5E9) + chr(0x5DC) + chr(0x5D5) + chr(0x5DD),                             # Hebrew, right to left
                chr(0x645) + chr(0x631) + chr(0x62D) + chr(0x628) + chr(0x627),                # Arabic, right to left
                chr(0x1F600), chr(0x1F44D) + chr(0x1F3FD),                                    # emoji, a skin tone
                "a plain space", "~!@#$%^&*()_+{}|:<>?`-=[];',./",
                # A mark that joins letters and draws a stroke of its own is seen, and kept: the Devanagari virama
                # in the word Hindi, and a Thai word with its vowel and tone marks.
                "".join(map(chr, (0x939, 0x93F, 0x928, 0x94D, 0x926, 0x940))),
                "".join(map(chr, (0xE44, 0xE17, 0xE22))) + "".join(map(chr, (0xE19, 0xE49, 0xE33))),
                # Khmer and Burmese with no stacker in them: the letters, vowels and tone marks are seen.
                "".join(map(chr, (0x1780, 0x17B6, 0x179A))), "".join(map(chr, (0x1019, 0x103C, 0x1014, 0x103A))))
        for text in seen:
            with self.subTest(text=text.encode("unicode_escape")):
                self.assertEqual(store_module.visible(text), text)

    # Each character is named as Unicode names it, in the words the docstring and the docs use.
    BLANKS = {      # three more blank symbols, beside Braille pattern blank and musical symbol null notehead
        "Egyptian hieroglyph full blank": 0x13441, "Egyptian hieroglyph half blank": 0x13442,
        "Khitan small script filler": 0x16FE4,
    }
    STACKERS = {    # the 13 marks Unicode 15.1 calls invisible stackers, and the one Unicode 16 adds
        "Myanmar sign virama": 0x1039, "Khmer sign coeng": 0x17D2, "Tai Tham sign sakot": 0x1A60,
        "Sundanese sign virama": 0x1BAB, "Meetei Mayek virama": 0xAAF6, "Kharoshthi virama": 0x10A3F,
        "Chakma virama": 0x11133, "Dives Akuru virama": 0x1193E, "Zanabazar Square subjoiner": 0x11A47,
        "Soyombo subjoiner": 0x11A99, "Masaram Gondi virama": 0x11D45, "Gunjala Gondi virama": 0x11D97,
        "Kawi conjoiner": 0x11F42, "Tulu-Tigalari conjoiner": 0x113D0,
    }
    JOINERS = {"Brahmi number joiner": 0x1107F, "Duployan thick letter selector": 0x1BC9D}       # two more such marks
    NEWER = {"Tulu-Tigalari conjoiner"}             # in Unicode from version 16, past the Unicode of Python 3.13
    RULED = {**BLANKS, **STACKERS, **JOINERS}

    def test_each_blank_symbol_stacker_and_joiner_shows_as_an_escape_by_name(self):
        """The three blank symbols the list left out, and the marks that draw nothing of their own and only change the
        letters beside them, are each shown as an escape, as the zero width joiner and non-joiner are."""
        self.assertEqual((len(self.BLANKS), len(self.STACKERS), len(self.JOINERS), len(self.RULED)), (3, 14, 2, 19))
        for name, code in self.RULED.items():
            char = chr(code)
            shown = f"\\u{code:04x}" if code < 0x10000 else f"\\U{code:08x}"
            with self.subTest(name):
                known = unicodedata.name(char, None)
                if known is None:                   # only the one this Python's Unicode does not have yet
                    self.assertIn(name, self.NEWER)
                    self.assertLess(tuple(map(int, unicodedata.unidata_version.split("."))), (16,))
                else:
                    self.assertEqual(known, name.upper())                  # the code point is the one named
                kept = store_module.visible(f"claude-code {char} 2.1")
                self.assertEqual(kept, f"claude-code {shown} 2.1")
                self.assertEqual(read_back(kept), f"claude-code {char} 2.1")               # nothing dropped
                self.assertEqual(store_module.visible(char * 3), shown * 3)

    def test_each_one_is_on_the_list_itself_whatever_this_pythons_unicode(self):
        """With Tulu-Tigalari conjoiner taken off the list, the test above still passes on Python 3.12 and 3.13. Their
        Unicode does not have it yet, and visible() shows every code point it does not know as an escape. A Python whose
        Unicode has it counts it as a mark it can print, and there only the list shows it as an escape. So each of the
        19 is held on the list itself, on every Python."""
        for name, code in self.RULED.items():
            with self.subTest(name):
                self.assertTrue(chr(code) in store_module._UNSEEN_PRINTABLE, f"{name} (U+{code:04X}) is not on the list")

    def test_the_docstring_and_the_docs_name_each_one_and_count_the_blank_symbols(self):
        docstring = " ".join(store_module.visible.__doc__.split())
        page = " ".join((ROOT / "docs" / "features-details.md").read_text(encoding="utf-8").split())
        for name, code in self.RULED.items():
            with self.subTest(name):
                self.assertIn(f"{name} (U+{code:04X})", docstring)
                self.assertIn(f"{name} (U+{code:04X})", page)
        for where, text in (("the docstring", docstring), ("the docs", page)):
            with self.subTest(where):
                for name, code in (("Braille pattern blank", 0x2800), ("musical symbol null notehead", 0x1D159)):
                    self.assertIn(f"{name} (U+{code:04X})", text)
                self.assertIn("five blank symbols", text)
                self.assertNotIn("two blank symbols", text)

    def test_a_name_in_khmer_or_burmese_shows_an_escape_where_a_stacker_stands(self):
        """What escaping those marks costs, said in the docs: everyday Khmer and Burmese words hold such a mark, so a
        name written in one shows an escape where the mark stands, and its letters as given."""
        khmer = "".join(map(chr, (0x1781, 0x17D2, 0x1798, 0x17C2, 0x179A)))        # the word Khmer, in Khmer
        burmese = "".join(map(chr, (0x1000, 0x1019, 0x1039, 0x1018, 0x102C)))      # the word for world, in Burmese
        name, version = "claude-code " + khmer, "2.1 " + burmese
        with self.assertLogs("parsica_chronicle.mcp", "INFO") as logs:
            transport = self.initialize_as(name, version)
        kept = ("claude-code " + khmer[0] + "\\u17d2" + khmer[2:], "2.1 " + burmese[:2] + "\\u1039" + burmese[3:])
        [row] = self.rows()
        self.assertEqual((row["client_name"], row["client_version"]), kept)
        self.assertEqual((read_back(row["client_name"]), read_back(row["client_version"])), (name, version))
        self.assertOneLineEach(logs)
        self.assertIn(f"initialize from {kept[0]} {kept[1]} (protocol", logs.output[0])
        self.assertEqual(self.opened_as(self.client, transport), "code")
        page = " ".join((ROOT / "docs" / "features-details.md").read_text(encoding="utf-8").split())
        self.assertIn("A name written in Khmer or Burmese", page)

    def test_none_of_them_changes_which_client_a_kept_name_names(self):
        """Escaping changes how a line reads and nothing else. Besides a person, one thing reads a kept name: the
        surface hint, which looks in it for a client's word (mcp_http.py, surface_from_client). With one of these
        characters before, after or inside such a word, or in place of its first or last letter, the kept name names the
        client the name as given names."""
        words = ("codex", "chatgpt", "openai", "claude-code", "claude code", "claudecode", "claude", "cursor")
        for name, code in self.RULED.items():
            char = chr(code)
            for word in words:
                for given in (char + word, word + char, char + word[1:], word[:-1] + char,
                              word[:3] + char + word[3:], char * 2 + word.upper(), char):
                    with self.subTest(name, given=given.encode("unicode_escape")):
                        self.assertEqual(surface_from_client(store_module.visible(given)),
                                         surface_from_client(given))


class HintTests(KeptCase):
    """The surface hint looked for a client's word in the name as the store keeps it, escapes and all, so the last digit
    of an escape could begin one: the zero width non-joiner (U+200C) before "laude-code" is kept as \\u200claude-code,
    which read as Claude Code, though the name as given names no client. Now the hint reads the name as the client gave
    it (store.as_given), so a kept name names the client the name as given names, and no other."""

    # A name as given that names no client, and the form it is kept in, which holds a client's word.
    CASES = ((chr(0x200C) + "laude-code", "\\u200claude-code", "code"), (chr(0x0C) + "odex", "\\x0codex", "codex"),
             (chr(0x0C) + "laude", "\\x0claude", "chat"), (chr(0x202C) + "hatgpt", "\\u202chatgpt", "chatgpt"),
             (chr(0xE007C) + "odex cli", "\\U000e007codex cli", "codex"))     # a tag character, past the basic plane

    def initialize_as(self, name):
        body = rpc("initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                                  "clientInfo": {"name": name, "version": CLAUDE_CODE[1]}})
        response = self.client.post("/mcp", headers={**self.auth, "Content-Type": "application/json"},
                                    content=json.dumps(body))
        self.assertEqual(response.status_code, 200)
        return response.headers["mcp-session-id"]

    def hint(self, transport):
        [row] = [row for row in self.rows() if row["id"] == transport]
        return TransportSession.of(row).surface

    def test_an_escape_never_begins_a_clients_word(self):
        for given, kept, word in self.CASES:
            with self.subTest(kept=kept):
                self.assertIsNone(surface_from_client(given))                  # as given, it names no client
                self.assertEqual(surface_from_client(kept), word)              # its kept form holds a client's word
                transport = self.initialize_as(given)
                [row] = [row for row in self.rows() if row["id"] == transport]
                self.assertEqual(row["client_name"], kept)
                self.assertIsNone(self.hint(transport))
                self.assertEqual(self.opened_as(self.client, transport), "chat")   # so the session's own word decides
                self.client = self.start()                                      # and after a restart, from the store
                self.assertEqual(self.opened_as(self.client, transport), "chat")

    def test_a_kept_name_names_the_client_the_name_as_given_names(self):
        """Every character whose number ends in hex c, where an escape's last digit is a c, before each ending a
        client's word can have; and the names clients really give, which are kept as given."""
        endings = ("laude-code", "laude code", "laudecode", "laude", "odex", "hatgpt")
        differ = []
        for code in range(0xC, 0x110000, 0x10):
            for ending in endings:
                given = chr(code) + ending
                kept = store_module.visible(given)
                if surface_from_client(store_module.as_given(kept)) != surface_from_client(given):
                    differ.append(kept)
        self.assertEqual(differ, [])
        for given, word in (("claude-code", "code"), ("Claude Code", "code"), ("openai-mcp (Codex)", "codex"),
                            ("ChatGPT", "chatgpt"), ("claude-ai", "chat"), ("Cursor", None)):
            with self.subTest(given=given):
                self.assertEqual(self.hint(self.initialize_as(given)), word)

    def test_a_backslash_a_client_gave_is_read_as_a_backslash(self):
        """A client whose own name holds a backslash and letters that look like an escape is read as it gave them:
        the kept form doubles its backslash, and reading it back gives the one."""
        for given, word in (("\\x0codex", "codex"), ("\\u200claude-code", "code"), ("\\\\n claude", "chat"),
                            ("c:\\tools\\ncodex", "codex"), ("\\", None)):
            with self.subTest(given=given):
                kept = store_module.visible(given)
                self.assertEqual(store_module.as_given(kept), given)
                self.assertEqual(surface_from_client(given), word)
                self.assertEqual(self.hint(self.initialize_as(given)), word)

    def test_as_given_reads_back_exactly_what_visible_was_given(self):
        samples = ["", "claude-code", "tab\tname\r\n", "nul\x00del\x7f", "lone\ud800 low\udfff",
                   "back\\slash \\n \\\\ \\x41 \\u0041 \\U00000041",
                   chr(0x200C) + "laude", chr(0x17D2) + chr(0x13441) + chr(0xE01EF),
                   chr(0x10FFFF) + chr(0xFFFF) + chr(0x100) + chr(0xFF), "caf" + chr(0xE9) + " " + chr(0x1F600)]
        samples += [chr(code) + "c" for code in range(0, 0x110000, 0x101)]
        for given in samples:
            kept = store_module.visible(given)
            self.assertEqual(store_module.as_given(kept), given, kept)
            self.assertEqual(read_back(kept), given, kept)                  # and by this module's own reading
        # Text that visible() did not write is left as it is where no character has the number an escape names.
        self.assertEqual(store_module.as_given("\\U99999999 and \\q"), "\\U99999999 and \\q")


class BusyTests(KeptCase):
    """With another writer holding the store, initialize and DELETE answer as main's did, not with an error after the
    store's five seconds. The connection id is advisory and never fails a call. A new one, or the end of one, waits the
    quarter second a seen stamp waits (Store.SEEN_WAIT_MS) and is then kept in memory, and the next call that finds the
    store free writes it."""

    UNKNOWN = "t_" + "0" * 24

    def held(self):
        """Another writer in the middle of a write: the store's write lock, held, by a connection that any thread
        may let go."""
        conn = sqlite3.connect(self.config.db_path, isolation_level=None, check_same_thread=False)
        conn.execute("BEGIN IMMEDIATE")
        return conn

    @staticmethod
    def release(writer):
        writer.execute("ROLLBACK")
        writer.close()

    def said(self, transport):
        """What the tool line says of a call on *transport*: a call to a tool there is not, which reads and writes
        nothing in the store."""
        with self.assertLogs("parsica_chronicle.mcp", "INFO") as logs:
            text, error = self.tool(self.client, transport, "no_such_tool")
        self.assertEqual((text, error), ("unknown tool 'no_such_tool'", True))
        [line] = [line for line in logs.output if line.startswith("INFO:parsica_chronicle.mcp:tool ")]
        return line.rsplit(" (", 1)[1][:-1]

    def ping(self, transport):
        response = self.client.post("/mcp", headers={**self.auth, "Mcp-Session-Id": transport}, json=rpc("ping"))
        self.assertEqual(response.json(), {"jsonrpc": "2.0", "id": 1, "result": {}})

    def test_initialize_answers_while_another_writer_holds_the_store(self):
        self.assertEqual(Store.SEEN_WAIT_MS, 250)
        writer = self.held()
        try:
            began = time.monotonic()
            transport = self.initialize(self.client)
            waited = time.monotonic() - began
            self.assertEqual(self.said(transport), "client claude-code")   # known meanwhile, from memory
        finally:
            self.release(writer)
        self.assertGreaterEqual(waited, 0.2)                 # the quarter second a seen stamp waits
        self.assertLess(waited, 2.0)                         # and not the store's five seconds
        self.assertEqual(self.rows(), [])                    # not written yet: the next call that finds it free does
        self.ping(transport)
        self.assertEqual([(r["id"], r["client_name"], r["client_version"], r["ended_at"]) for r in self.rows()],
                         [(transport, *CLAUDE_CODE, None)])
        self.client = self.start()                           # and from then on, a restart forgets it no more
        self.assertEqual(self.opened_as(self.client, transport), "code")

    def test_delete_answers_while_another_writer_holds_the_store(self):
        transport = self.initialize(self.client)
        writer = self.held()
        try:
            began = time.monotonic()
            response = self.client.delete("/mcp", headers={**self.auth, "Mcp-Session-Id": transport})
            waited = time.monotonic() - began
            self.assertEqual(response.status_code, 204)
            self.assertEqual(self.said(transport), "unknown id")           # ended at once, though not yet written
        finally:
            self.release(writer)
        self.assertGreaterEqual(waited, 0.2)
        self.assertLess(waited, 2.0)
        self.assertEqual([row["ended_at"] for row in self.rows()], [None])
        self.ping(transport)                                 # the next call writes the end
        [row] = self.rows()
        self.assertIsNotNone(row["ended_at"])
        self.client = self.start()
        self.assertEqual(self.opened_as(self.client, transport), "chat")

    def test_a_connection_made_and_ended_while_the_store_is_held_is_written_ended(self):
        writer = self.held()
        try:
            transport = self.initialize(self.client)
            response = self.client.delete("/mcp", headers={**self.auth, "Mcp-Session-Id": transport})
            self.assertEqual(response.status_code, 204)
            self.assertEqual(self.said(transport), "unknown id")
        finally:
            self.release(writer)
        self.ping(transport)
        [row] = self.rows()
        self.assertEqual((row["id"], row["client_name"], row["client_version"]), (transport, *CLAUDE_CODE))
        self.assertIsNotNone(row["ended_at"])
        self.assertGreaterEqual(row["ended_at"], row["created_at"])

    def test_a_delete_of_an_id_never_given_or_ended_keeps_nothing_waiting(self):
        """An id the server never gave, or one ended already, has nothing to end: while another writer holds the
        store, its DELETE keeps nothing in memory and waits for no writer, and nothing is written for it after."""
        ended = self.initialize(self.client)
        self.client.delete("/mcp", headers={**self.auth, "Mcp-Session-Id": ended})
        [row] = self.rows()
        writer = self.held()
        try:
            with self.assertNoLogs("parsica_chronicle.store", "INFO"):
                for transport in (self.UNKNOWN, ended):
                    response = self.client.delete("/mcp", headers={**self.auth, "Mcp-Session-Id": transport})
                    self.assertEqual(response.status_code, 204)
        finally:
            self.release(writer)
        self.ping(ended)
        self.assertEqual(self.rows(), [row])

    def test_the_connection_id_never_fails_a_call(self):
        """Whatever else goes wrong with the transport sessions in the store, the call is served: initialize
        answers, without an id; a call with one is served as one with an id the server does not know; DELETE
        answers 204. The log says what went wrong."""
        broken = mock.Mock(side_effect=sqlite3.OperationalError("disk I/O error"))
        with mock.patch.object(Store, "open_transport", broken), mock.patch.object(Store, "transport", broken), \
                mock.patch.object(Store, "end_transport", broken), \
                self.assertLogs("parsica_chronicle.mcp", "INFO") as logs:
            response = self.client.post("/mcp", headers=self.auth, json=rpc("initialize", {
                "protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": CLAUDE_CODE[0]}}))
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json()["result"]["serverInfo"]["name"], "chronicle")
            self.assertNotIn("mcp-session-id", response.headers)
            self.assertEqual(self.said(self.UNKNOWN), "unknown id")
            response = self.client.delete("/mcp", headers={**self.auth, "Mcp-Session-Id": self.UNKNOWN})
            self.assertEqual(response.status_code, 204)
        self.assertEqual(broken.call_count, 3)
        self.assertEqual(sum("disk I/O error" in line for line in logs.output), 2)    # initialize and DELETE


    def test_what_waited_in_memory_leaves_it_once_written(self):
        """Before this test, nothing held that a connection, or the end of one, leaves memory once it is written. Left
        there, every later call would open a write for nothing, and wait for any writer that held the store. Once the
        next free call has written them, a call made while the store is held again waits for no writer and writes
        nothing."""
        ended = self.initialize(self.client)
        writer = self.held()
        try:
            made = self.initialize(self.client)                                         # given while held
            response = self.client.delete("/mcp", headers={**self.auth, "Mcp-Session-Id": ended})   # ended while held
            self.assertEqual(response.status_code, 204)
        finally:
            self.release(writer)
        self.ping(made)                                                                   # writes both
        rows = {row["id"]: row for row in self.rows()}
        self.assertEqual(set(rows), {ended, made})
        self.assertIsNotNone(rows[ended]["ended_at"])
        self.assertIsNone(rows[made]["ended_at"])
        writer = self.held()
        try:
            with self.assertNoLogs("parsica_chronicle.store", "INFO"):
                began = time.monotonic()
                self.ping(made)
                self.assertEqual(self.said(made), "client claude-code")
                self.assertEqual(self.said(ended), "unknown id")
                waited = time.monotonic() - began
        finally:
            self.release(writer)
        self.assertLess(waited, 0.2)                                                      # no writer waited for
        self.assertEqual({row["id"]: row for row in self.rows()}, rows)                   # and nothing written

    def test_a_call_waits_for_another_writer_once_at_most(self):
        """A call on a stored id waited twice, 0.51 seconds, while another writer held the store and a connection waited
        in memory: once to write what waited, and once more to move its own last use. A call that has found the store
        held once now leaves its last use for a later call, so it waits SEEN_WAIT_MS once at most. The wait is stretched
        here so that once and twice cannot be mistaken for each other on a slow computer."""
        old = self.initialize(self.client)
        [row] = self.rows()
        later = datetime.fromisoformat(row["last_seen"].replace("Z", "+00:00")) + timedelta(minutes=2)
        with mock.patch.object(Store, "SEEN_WAIT_MS", 600), \
                mock.patch("parsica_chronicle.store.utcnow", return_value=later):
            writer = self.held()
            try:
                made = self.initialize(self.client)                       # waits in memory
                began = time.monotonic()
                self.ping(old)                                            # a stored id whose last use is due to move
                waited = time.monotonic() - began
            finally:
                self.release(writer)
            self.assertGreaterEqual(waited, 0.5)                          # it waited for the writer once
            self.assertLess(waited, 1.0)                                  # and not a second time
            self.assertEqual(self.rows(), [row])                          # its last use left for a later call
            self.ping(old)                                                # the store free: both written
        rows = {r["id"]: r for r in self.rows()}
        self.assertEqual(set(rows), {old, made})
        self.assertEqual(rows[old]["last_seen"], iso(later))

    def test_a_call_waits_once_when_a_second_writer_takes_the_store_after_the_first(self):
        """The double wait again, in the case its first fix left: what waited in memory is written once the writer that
        held the store lets go, part way through the call's one wait, and a second writer takes the store at once. The
        call does not wait for that one too: its last use moves only if no writer holds the store at that moment, and is
        left for a later call here. The wait is stretched, as above."""
        old = self.initialize(self.client)
        [row] = self.rows()
        later = datetime.fromisoformat(row["last_seen"].replace("Z", "+00:00")) + timedelta(minutes=2)
        first = self.held()
        try:
            made = self.initialize(self.client)                           # waits in memory
        except BaseException:
            self.release(first)
            raise
        real, second = Store._write_transports, []

        def written_then_taken(store):
            threading.Timer(0.3, self.release, [first]).start()          # the first writer lets go 0.3 s in
            done = real(store)                                            # so what waited is written
            second.append(self.held())                                    # and a second writer takes the store
            return done

        with mock.patch.object(Store, "SEEN_WAIT_MS", 1500), \
                mock.patch("parsica_chronicle.store.utcnow", return_value=later), \
                mock.patch.object(Store, "_write_transports", written_then_taken), \
                self.assertLogs("parsica_chronicle.store", "INFO") as logs:
            began = time.monotonic()
            try:
                self.ping(old)                                            # a stored id whose last use is due
            finally:
                waited = time.monotonic() - began
                for writer in second:
                    self.release(writer)
        self.assertEqual(len(second), 1)
        self.assertGreaterEqual(waited, 0.25)                             # it waited for the first writer
        self.assertLess(waited, 1.2)                                      # and not for the second
        self.assertIn("INFO:parsica_chronicle.store:a transport session's last use was not moved: another writer "
                      "holds the store; a later call moves it", logs.output)
        rows = {r["id"]: r for r in self.rows()}
        self.assertEqual(set(rows), {old, made})                          # what waited is written
        self.assertEqual(rows[old]["last_seen"], row["last_seen"])        # its last use left for a later call
        with mock.patch("parsica_chronicle.store.utcnow", return_value=later):
            self.ping(old)                                                # the store free: it moves
        self.assertEqual({r["id"]: r for r in self.rows()}[old]["last_seen"], iso(later))


class SaidTests(KeptCase):
    """The tool line in the log names the client a call's id names, or says the call came with an id the server does not
    know (one it never gave, or one ended) or with none, and a pin the server refuses because it cannot place the call
    says which. The first refused try then shows its own cause."""

    UNKNOWN = "t_" + "0" * 24

    def tool_lines(self, logs):
        """The log's tool lines, each without its time."""
        return [re.sub(r" in \d+ ms", "", line.split(":", 2)[2]) for line in logs.output
                if line.startswith("INFO:parsica_chronicle.mcp:tool ")]

    def test_the_tool_line_names_the_calls_client_or_says_unknown_id_or_no_id(self):
        known = self.initialize(self.client)
        unnamed = self.initialize(self.client, name=None)
        ended = self.initialize(self.client, name="codex-mcp-client")
        self.client.delete("/mcp", headers={**self.auth, "Mcp-Session-Id": ended})
        self.client = self.start()                           # through a restart, which forgets none of them
        with self.assertLogs("parsica_chronicle.mcp", "INFO") as logs:
            for transport in (known, unnamed, self.UNKNOWN, ended, None, ""):     # "": the header, empty
                text, error = self.tool(self.client, transport, "memory_open")
                self.assertFalse(error, text)
        self.assertEqual(self.tool_lines(logs), [
            "tool memory_open session=- ok (client claude-code)", "tool memory_open session=- ok (unnamed client)",
            "tool memory_open session=- ok (unknown id)", "tool memory_open session=- ok (unknown id)",
            "tool memory_open session=- ok (no id)", "tool memory_open session=- ok (no id)"])

    def test_a_call_batched_with_its_initialize_is_on_the_connection_that_initialize_makes(self):
        with self.assertLogs("parsica_chronicle.mcp", "INFO") as logs:
            response = self.client.post("/mcp", headers=self.auth, json=[
                rpc("initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                                   "clientInfo": {"name": CLAUDE_CODE[0], "version": CLAUDE_CODE[1]}}),
                rpc("tools/call", {"name": "memory_open", "arguments": {}}, msg_id=2)])
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.tool_lines(logs), ["tool memory_open session=- ok (client claude-code)"])

    def test_a_pin_the_server_cannot_place_says_which(self):
        known = self.initialize(self.client)
        text, error = self.tool(self.client, known, "memory_open", subject="website")
        session = re.search(r"Session (s_[a-z0-9]+)", text).group(1)
        text, error = self.tool(self.client, known, "memory_record", session=session, kind="decision",
                                source="stated", text="Website deploys run at 03:00 UTC.", subject="website")
        self.assertFalse(error, text)
        record = record_id(text)
        store = Store(self.config.db_path)
        store.record_prompt(session, "Pin it.")
        elsewhere = self.initialize(self.client, name="mcp-inspector")            # a name that places no surface
        cases = ((None, "no id", "since it came with no connection id"),
                 (self.UNKNOWN, "unknown id", "since it came with a connection id the server does not know"),
                 (elsewhere, "client mcp-inspector", "since its client gave no name the server knows"))
        with self.assertLogs("parsica_chronicle.mcp", "INFO") as logs:
            for transport, said, why in cases:
                with self.subTest(said=said):
                    text, error = self.tool(self.client, transport, "memory_pin", session=session, id=record,
                                            quote="Pin it.")
                    self.assertTrue(error, text)
                    self.assertIn(f"the server cannot tell which surface this call comes from, {why}, so it cannot "
                                  "hold the call against the Claude Code session it names", text)
                    self.assertNotIn("inspector", text)       # the log names the client; a refusal never does
        self.assertEqual(self.tool_lines(logs), [f"tool memory_pin session={session} error ({said})"
                                                 for _, said, _ in cases])
        refused, total = store.pin_log(kind="refused", entry=record)   # each try kept, with the cause it gave
        self.assertEqual(total, 3)
        for _, said, why in cases:
            self.assertEqual(sum(why in row["reason"] for row in refused), 1, said)
        self.assertFalse(store.get_record(record)["pinned"])
        text, error = self.tool(self.client, known, "memory_pin", session=session, id=record, quote="Pin it.")
        self.assertFalse(error, text)                         # the connection the server knows still pins
        self.assertTrue(store.get_record(record)["pinned"])

    def test_a_wrong_shaped_id_is_refused_first_and_a_real_one_with_its_cause(self):
        """A pin whose id is not one is refused for that before anything asks where the call came from, whatever its
        connection, and shows as an id of the wrong shape, never as a new record; a real id from a call the server
        cannot place shows the cause this section gives."""
        known = self.initialize(self.client)
        text, error = self.tool(self.client, known, "memory_open", subject="website")
        session = re.search(r"Session (s_[a-z0-9]+)", text).group(1)
        text, error = self.tool(self.client, known, "memory_record", session=session, kind="decision",
                                source="stated", text="Website deploys run at 03:00 UTC.", subject="website")
        record = record_id(text)
        Store(self.config.db_path).record_prompt(session, "Pin it.")
        for transport in (None, self.UNKNOWN):
            with self.subTest(transport=transport):
                text, error = self.tool(self.client, transport, "memory_pin", session=session,
                                        id="the deploy record", quote="Pin it.")
                self.assertTrue(error, text)
                self.assertIn("id must be a record id or a journal entry id, r_ or j_ and ten characters, such as "
                              "r_0123456789; nothing was pinned", text)
                self.assertNotIn("which surface", text)
        text, error = self.tool(self.client, self.UNKNOWN, "memory_pin", session=session, id=record, quote="Pin it.")
        self.assertIn("since it came with a connection id the server does not know", text)
        history, error = self.tool(self.client, known, "memory_pin", session=session, history=True, kind="refused")
        self.assertFalse(error, history)
        self.assertIn("3 in all", history)
        self.assertEqual(history.count("REFUSED pin of an id of the wrong shape (not kept) by memory_pin"), 2)
        self.assertEqual(history.count("why: the id given is not a record or journal entry id"), 2)
        self.assertEqual(history.count(f"REFUSED pin of {record} by memory_pin"), 1)
        self.assertEqual(history.count("since it came with a connection id the server does not know"), 1)
        self.assertNotIn("a new record", history)
        self.assertNotIn("the deploy record", history)


class LayoutTests(unittest.TestCase):
    def test_a_layout_25_store_moves_to_26_keeping_every_row(self):
        ctx = make_ctx(surface="code")
        code = open_session(ctx)
        record_id(ok(ctx, "memory_record", session=code, kind="fact", source="stated", text="Deploys run at 03:00."))
        ok(ctx, "journal_write", session=code, kind="note", text="Check the deploy.", **{"for": "all"})
        path = ctx.config.db_path
        rewind(path, 25)                                     # main's layout 25, exactly: no transport_sessions
        with closing(sqlite3.connect(path)) as conn:
            tables = [name for (name,) in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%' ORDER BY name")]
            self.assertNotIn("transport_sessions", tables)
            before = {name: conn.execute(f'SELECT * FROM "{name}"').fetchall() for name in tables
                      if not name.endswith(("_data", "_idx", "_docsize", "_config", "_content")) and name != "meta"}
            meta = conn.execute("SELECT * FROM meta WHERE key != 'schema_version' ORDER BY key").fetchall()
        moved = Store(path)
        self.assertEqual((moved.meta_get("schema_version"), SCHEMA_VERSION), ("26", 26))
        with closing(sqlite3.connect(path)) as conn:
            after = {name: conn.execute(f'SELECT * FROM "{name}"').fetchall() for name in before}
            self.assertEqual(conn.execute("SELECT * FROM meta WHERE key != 'schema_version' ORDER BY key").fetchall(),
                             meta)
            self.assertEqual(conn.execute("SELECT count(*) FROM transport_sessions").fetchone()[0], 0)
        self.assertEqual(after, before)                      # every row of every table kept, the layout line aside
        self.assertTrue(any(before.values()))

    def test_a_build_that_knows_layout_25_refuses_the_moved_store_as_it_stands(self):
        path = make_config().db_path
        Store(path).open_transport(*CLAUDE_CODE, LATEST_PROTOCOL)
        with closing(sqlite3.connect(path)) as conn:
            before = conn.execute("SELECT type, name, sql FROM sqlite_master ORDER BY name").fetchall()
            rows = conn.execute("SELECT * FROM transport_sessions").fetchall()
        with mock.patch.object(store_module, "SCHEMA_VERSION", 25):
            with self.assertRaises(StoreError) as refused:
                Store(path)
        self.assertIn("the database is schema version 26 and this build knows version 25; refusing to open it",
                      str(refused.exception))
        with closing(sqlite3.connect(path)) as conn:
            self.assertEqual(conn.execute("SELECT type, name, sql FROM sqlite_master ORDER BY name").fetchall(),
                             before)
            self.assertEqual(conn.execute("SELECT * FROM transport_sessions").fetchall(), rows)


class DocsTests(unittest.TestCase):
    def test_the_documents_say_what_is_kept_and_what_an_update_to_26_means(self):
        features = (ROOT / "docs" / "features-details.md").read_text(encoding="utf-8")
        section = features.split("## Connections kept through a restart", 1)[1].split("\n## ", 1)[0]
        for words in ("Nothing is deleted.", "Store layout 26."):
            self.assertIn(words, section)
        # What the log says of a call's connection, and what each client does after the update: a cloud Claude Code seat
        # comes through a relay that keeps its old connection, so it starts a new session, and Reconnect is offered only
        # to a Claude Code that connects to the service itself.
        flat = " ".join(section.split())
        for words in ("`(client claude-code)`", "`(unknown id)`", "`(no id)`",
                      "In a Claude Code session in the cloud, start a new session", "Anthropic's relay",
                      "A Claude Code that connects to the service itself connects again with `/mcp` and then "
                      "Reconnect"):
            self.assertIn(words, flat)
        self.assertNotIn("in Claude Code, `/mcp` and then Reconnect, or a new session;", flat)
        # The fourth ending of a tool line, a name kept and written visibly, and a busy store that fails no call.
        for words in ("or with `(unnamed client)` for a connection whose client gave no name, or a name that was "
                      "not kept,",
                      "**One name, one line.**", "is shown as an escape, such as `\\n` for a line break, and each "
                      "backslash as two", "nothing in it is dropped",
                      "**Never in the way of a call.**", "The id is advisory, and nothing about it fails a call.",
                      "waits a quarter of a second at most and is then kept in memory until a later call finds the "
                      "store free"):
            self.assertIn(words, flat)
        # What a person cannot see, each piece of a client's text the log writes, and one wait for another
        # writer at most.
        for words in ("each character a person cannot see in it is shown as an escape",
                      "the marks, embeddings and overrides that set which way text runs",
                      "Everything else a client sends that the log writes is shown the same way, one line each",
                      "A call waits for another writer once at most: when it has just tried to write what waited in "
                      "memory, when its connection was last used moves only if no writer holds the store at that "
                      "moment, and is otherwise left for a later call."):
            self.assertIn(words, flat)
        readme = (ROOT / "docs" / "index.md").read_text(encoding="utf-8")
        self.assertIn("(features-details.md#connections-kept-through-a-restart)", readme)

    def test_the_documents_give_the_numbers_the_code_keeps(self):
        """Before this test, nothing held features.md's 200 characters, its once a minute, or its quarter of
        a second."""
        features = (ROOT / "docs" / "features-details.md").read_text(encoding="utf-8")
        section = features.split("## Connections kept through a restart", 1)[1].split("\n## ", 1)[0]
        flat = " ".join(section.split())
        self.assertEqual(Store.CLIENT_FIELD_MAX, 200)
        self.assertIn(f"Each is kept to its first {Store.CLIENT_FIELD_MAX} characters.", flat)
        self.assertEqual(Store.TRANSPORT_SEEN_EVERY, timedelta(minutes=1))
        self.assertIn("When it was last used moves at most once a minute.", flat)
        self.assertEqual(Store.SEEN_WAIT_MS, 250)
        self.assertIn("waits a quarter of a second at most", flat)

    def test_the_documents_say_which_client_a_kept_name_names_and_what_a_failed_hooks_line_reads(self):
        """The hint reads the name as given, and a failed hook's line reads the path the access line reads."""
        features = (ROOT / "docs" / "features-details.md").read_text(encoding="utf-8")
        section = features.split("## Connections kept through a restart", 1)[1].split("\n## ", 1)[0]
        flat = " ".join(section.split())
        for words in ("**Which client a name names.** A call is placed by the name as the client gave it, never by "
                      "the letters of an escape.",
                      "it reads each escape back to the one character it stands for, so an escape neither begins "
                      "nor ends a word",
                      "**A hook that fails.** Its line in the log names the path the access line names: the path "
                      "the service routed, with the token masked",
                      "A Host header a client sends changes neither line."):
            self.assertIn(words, flat)
        # The page's own example, as the code keeps it and reads it.
        given = chr(0x200C) + "laude-code"
        kept = store_module.visible(given)
        self.assertIn("goes on `laude-code` is kept as `" + kept + "`. It names no client", flat)
        self.assertEqual(surface_from_client(kept), "code")                    # the kept form holds a client's word
        self.assertIsNone(surface_from_client(store_module.as_given(kept)))    # and is read as the name given
        self.assertIsNone(surface_from_client(given))


if __name__ == "__main__":
    unittest.main()
