"""The mirror passes the credential gate: a credential in a prompt or a reply is masked before it is stored.

Every fixture that looks like a secret is assembled from parts below; none is a
real secret and none appears whole in this file.
"""

import unittest
from datetime import timedelta

from starlette.testclient import TestClient

from parsica_chronicle.app import create_app
from parsica_chronicle.gates import CREDENTIAL_PATTERNS, looks_like_credential, mask_credentials, mask_label
from parsica_chronicle.store import Store, iso, utcnow

from helpers import TOKEN, make_config, make_ctx, ok, open_session

UUID = "0f1e2d3c-4b5a-6978-8a9b-0c1d2e3f4a5b"


def part(prefix: str, body_char: str, length: int) -> str:
    """Assemble a credential-shaped string from parts; nothing here is a real secret."""
    return prefix + body_char * length


BEGIN_KEY = "-----BEGIN " + "PRIV" + "ATE KEY-----"
END_KEY = "-----END " + "PRIV" + "ATE KEY-----"

# One fixture per credential pattern, keyed by the label the gate gives it.
FIXTURES = {
    "an Anthropic API key": part("sk-ant-" + "api03-", "A", 40),
    "an OpenAI project key": part("sk-" + "proj-", "B", 40),
    "an sk- API key": part("sk" + "-", "C", 32),
    "a Hugging Face token": part("hf" + "_", "D", 30),
    "a JWT": part("ey" + "J", "E", 60) + "." + "P" * 40 + "." + "S" * 43,
    "a GitHub token": part("gh" + "p_", "F", 36),
    "a GitHub fine-grained token": part("github" + "_pat_", "G", 40),
    "a Discord bot token": part("M" + "T", "K", 24) + "." + "L" * 6 + "." + "M" * 27,
    "an AWS access key id": part("AK" + "IA", "Q", 16),
    "an AWS secret access key": "AWS_SECRET" + "_ACCESS_KEY=" + "R" * 18 + "/" + "s" * 10 + "+" + "7" * 10,
    "a Slack token": part("xo" + "xb-", "1", 24),
    "a bearer token": "Bear" + "er " + "H" * 40,
    "a token assignment": "tok" + "en=" + "I" * 40,
    "a password assignment": "pass" + "word: " + "J" * 12,
    "a private key": BEGIN_KEY + "\n" + "N" * 64 + "\n" + "O" * 20 + "\n" + END_KEY,
}


def assert_masked(test: unittest.TestCase, stored: str, fixture: str, label: str) -> None:
    test.assertNotIn(fixture, stored)
    test.assertIn(mask_label(label), stored)
    test.assertIsNone(looks_like_credential(stored), stored)


class MaskTests(unittest.TestCase):
    def test_every_pattern_has_a_fixture(self):
        self.assertEqual(set(FIXTURES), {label for label, _pattern in CREDENTIAL_PATTERNS})

    def test_each_fixture_is_masked_whole_under_its_own_label(self):
        for label, fixture in FIXTURES.items():
            with self.subTest(label=label):
                masked, labels = mask_credentials("before " + fixture + " after")
                self.assertEqual(labels, [label])
                self.assertEqual(masked, "before " + mask_label(label) + " after")

    def test_the_mask_reads_as_a_label(self):
        self.assertEqual(mask_label("a GitHub token"), "[credential removed: GitHub token]")
        self.assertEqual(mask_label("an Anthropic API key"), "[credential removed: Anthropic API key]")

    def test_a_mask_covers_the_whole_credential(self):
        # A JWT loses its payload and signature, not only the header the pattern matches.
        masked, _ = mask_credentials("use " + FIXTURES["a JWT"] + " now")
        self.assertEqual(masked, "use [credential removed: JWT] now")
        # A private-key marker in a variable name takes the value with it.
        masked, _ = mask_credentials("SSH_" + "PRIV" + "ATE_KEY=" + "Z" * 30 + " and more")
        self.assertEqual(masked, "SSH_[credential removed: private key] and more")
        # A private key with no END line is masked to the end of the text.
        masked, _ = mask_credentials("cut off " + BEGIN_KEY + "\n" + "N" * 30 + "\n" + "O" * 30)
        self.assertEqual(masked, "cut off [credential removed: private key]")

    def test_overlapping_matches_become_one_mask(self):
        text = "Authorization: " + "Bear" + "er " + FIXTURES["an Anthropic API key"] + " sent"
        masked, labels = mask_credentials(text)
        self.assertEqual(masked, "Authorization: [credential removed: bearer token] sent")
        self.assertEqual(labels, ["a bearer token"])
        masked, labels = mask_credentials("pass" + "word=" + FIXTURES["a GitHub token"])
        self.assertEqual(masked, "[credential removed: password assignment]")

    def test_several_credentials_are_each_masked(self):
        text = "key " + FIXTURES["a GitHub token"] + " and id " + FIXTURES["an AWS access key id"] + "."
        masked, labels = mask_credentials(text)
        self.assertEqual(masked, "key [credential removed: GitHub token] and id [credential removed: AWS access key id].")
        self.assertEqual(labels, ["a GitHub token", "an AWS access key id"])

    def test_text_without_a_credential_comes_back_unchanged(self):
        for text in ORDINARY:
            with self.subTest(text=text[:40]):
                self.assertEqual(mask_credentials(text), (text, []))


ORDINARY = (
    "Deploy the Caddyfile, then check /health for schema_version 2.",
    "the token travels as a network secret on the cloud environment",
    "password rotation happens quarterly; the private key lives in the vault",
    "Bearer tokens go in the Authorization header",
    "skills live under .claude/skills and sk-short stays",
    "Multi-line\n  indented code: x = f(y)\n\ttab, emoji free, unicode: café über",
    "",
)


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.store = Store(make_config().db_path)
        self.store.register_session(UUID, "code", subject="chronicle")

    def test_each_credential_is_masked_in_the_prompt_and_the_reply(self):
        for i, (label, fixture) in enumerate(FIXTURES.items(), start=1):
            with self.subTest(label=label):
                n = self.store.record_prompt(UUID, "please use " + fixture + " for the deploy")
                self.assertEqual(self.store.record_reply(UUID, "I used " + fixture + " as asked."), n)
                self.assertEqual(n, i)
                turn = self.store.turns_for(UUID, n, n)[0]
                assert_masked(self, turn["prompt"], fixture, label)
                assert_masked(self, turn["reply"], fixture, label)
                self.assertEqual(turn["prompt"], "please use " + mask_label(label) + " for the deploy")
                self.assertEqual(turn["reply"], "I used " + mask_label(label) + " as asked.")

    def test_a_turn_without_credentials_is_stored_unchanged(self):
        for text in ORDINARY:
            with self.subTest(text=text[:40]):
                n = self.store.record_prompt(UUID, text)
                self.store.record_reply(UUID, text)
                turn = self.store.turns_for(UUID, n, n)[0]
                self.assertEqual((turn["prompt"], turn["reply"]), (text, text))

    def test_a_second_prompt_is_masked_before_it_is_joined(self):
        self.store.record_prompt(UUID, "first, nothing secret")
        self.store.record_prompt(UUID, "second " + FIXTURES["a Slack token"])
        turn = self.store.turns_for(UUID, 1, 1)[0]
        self.assertEqual(turn["prompt"], "first, nothing secret\nsecond [credential removed: Slack token]")

    def test_insert_turn_is_gated_too(self):
        self.store.insert_turn("s-direct", 1, "p " + FIXTURES["a Hugging Face token"], "r " + FIXTURES["a JWT"])
        turn = self.store.turns_for("s-direct", 1, 1)[0]
        self.assertEqual((turn["prompt"], turn["reply"]),
                         ("p [credential removed: Hugging Face token]", "r [credential removed: JWT]"))

    def test_the_log_names_the_label_and_never_the_credential(self):
        fixture = FIXTURES["an Anthropic API key"]
        with self.assertLogs("parsica_chronicle.store", level="INFO") as logs:
            self.store.record_prompt(UUID, "here: " + fixture)
        line = "\n".join(logs.output)
        self.assertIn("an Anthropic API key", line)
        self.assertNotIn(fixture, line)
        self.assertNotIn(fixture[:20], line)


class ArchiveTests(unittest.TestCase):
    def test_the_archive_keeps_the_mask(self):
        ctx = make_ctx()
        store = ctx.store
        old = iso(utcnow() - timedelta(days=15))
        for i, (label, fixture) in enumerate(FIXTURES.items(), start=1):
            store.insert_turn("s-old", i, "asked about Caddy with " + fixture, "answered with " + fixture, created_at=old)
        self.assertEqual(store.archive_turns(days=14), len(FIXTURES))
        with store.connect() as conn:
            rows = conn.execute("SELECT n, prompt, reply FROM turns_archive WHERE session = 's-old' ORDER BY n").fetchall()
        self.assertEqual(len(rows), len(FIXTURES))
        for row, (label, fixture) in zip(rows, FIXTURES.items()):
            with self.subTest(label=label):
                assert_masked(self, row["prompt"], fixture, label)
                assert_masked(self, row["reply"], fixture, label)
        text = ok(ctx, "memory_search", session=open_session(ctx), query="Caddy", include_turns=True, limit=50)
        self.assertIn("archived turn", text)
        self.assertIn("[credential removed:", text)
        for fixture in FIXTURES.values():
            self.assertNotIn(fixture, text)
        self.assertIsNone(looks_like_credential(text))


class HookRouteTests(unittest.TestCase):
    def test_the_hook_route_stores_the_turn_masked(self):
        config = make_config()
        store = Store(config.db_path)
        client = TestClient(create_app(config, store))
        auth = {"Authorization": f"Bearer {TOKEN}"}
        base = {"session_id": UUID, "cwd": "/home/user/Chronicle"}
        fixture = FIXTURES["a GitHub fine-grained token"]
        r = client.post("/hooks/turn", headers=auth,
                        json={**base, "hook_event_name": "UserPromptSubmit", "prompt": "clone with " + fixture})
        self.assertEqual(r.status_code, 204)
        r = client.post("/hooks/turn", headers=auth,
                        json={**base, "hook_event_name": "Stop", "last_assistant_message": "cloned using " + fixture})
        self.assertEqual(r.status_code, 204)
        turn = store.turns_for(UUID, 1, 1)[0]
        self.assertEqual(turn["prompt"], "clone with [credential removed: GitHub fine-grained token]")
        self.assertEqual(turn["reply"], "cloned using [credential removed: GitHub fine-grained token]")


if __name__ == "__main__":
    unittest.main()
