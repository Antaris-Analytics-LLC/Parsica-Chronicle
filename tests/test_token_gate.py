"""Two credentials no pattern caught: the server's own tokens, by exact value, and AWS secret access keys
with their name. Records, journal entries and pages refuse them; mirrored turns mask them.

Every token and key below is assembled from parts; none is real and none appears whole in this file.
"""

import unittest
from datetime import timedelta

from starlette.testclient import TestClient

from parsica_chronicle.app import create_app
from parsica_chronicle.config import load
from parsica_chronicle.gates import looks_like_credential, mask_credentials
from parsica_chronicle.importer import import_export
from parsica_chronicle.store import Store, iso, utcnow

from helpers import TOKEN, fail, make_config, make_ctx, ok, open_session, temp_store_path

UUID = "0f1e2d3c-4b5a-6978-8a9b-0c1d2e3f4a5b"
SECOND = "rotation-" + "fedcba9876543210" * 2 + "-x"     # a second accepted token, as during a rotation
HOST = "https://chronicle.example.com"

# The three places a server token turns up, from the issue: the path door, the env line, bare.
TOKEN_TEXTS = {
    "path door": "connector URL " + HOST + "/t/" + TOKEN + "/mcp",
    "env line": "CHRONICLE" + "_TOKENS=" + TOKEN,
    "bare": "the value is " + TOKEN + " for now",
}
TOKEN_MASKED = {
    "path door": "connector URL " + HOST + "/t/[credential removed: Chronicle token]/mcp",
    "env line": "CHRONICLE" + "_TOKENS=[credential removed: Chronicle token]",
    "bare": "the value is [credential removed: Chronicle token] for now",
}

AWS_VALUE = "R" * 18 + "/" + "s" * 10 + "+" + "7" * 10       # 40 characters, the shape of a secret access key
AWS_NAME_UPPER = "AWS_SECRET" + "_ACCESS_KEY"
AWS_NAME_LOWER = "aws_secret" + "_access_key"
AWS_TEXTS = {
    "env": "export " + AWS_NAME_UPPER + "=" + AWS_VALUE,
    "ini": "[default]\n" + AWS_NAME_LOWER + " = " + AWS_VALUE + "\nregion = us-east-1",
    "json": '{"' + AWS_NAME_LOWER + '": "' + AWS_VALUE + '"}',
    "yaml": AWS_NAME_LOWER + ": " + AWS_VALUE,
}
AWS_MASKED = {
    "env": "export [credential removed: AWS secret access key]",
    "ini": "[default]\n[credential removed: AWS secret access key]\nregion = us-east-1",
    "json": '{"[credential removed: AWS secret access key]"}',
    "yaml": "[credential removed: AWS secret access key]",
}

# Forty characters that are not a credential: commit hashes, and a bare key-shaped value with no name.
COMMIT = "c51479d64f" + "3bc8d1c9cb" + "5257eae4bf" + "46802d1277"     # a made-up commit id
UNTOUCHED = (
    "Merged as " + COMMIT + " on main.",
    "git log: commit " + "fc1ccf4277" + "1e6862e683" + "bc299eba3e" + "ed1faa24c2" + "\nAuthor: Sam",
    "the value " + AWS_VALUE + " with no name in front of it",
    AWS_NAME_UPPER + " is set in the environment, the value is not here",
)


class GateTests(unittest.TestCase):
    def test_server_tokens_are_caught_wherever_they_appear(self):
        for where, text in TOKEN_TEXTS.items():
            with self.subTest(where=where):
                self.assertEqual(looks_like_credential(text, (TOKEN,)), "a Chronicle token")
                self.assertEqual(mask_credentials(text, (TOKEN,)), (TOKEN_MASKED[where], ["a Chronicle token"]))

    def test_without_the_secrets_the_token_is_just_text(self):
        # The gate knows the token only because the server tells it; nothing about its shape gives it away.
        self.assertIsNone(looks_like_credential(TOKEN_TEXTS["bare"]))

    def test_a_mask_that_holds_a_server_token_is_labelled_as_one(self):
        text = "Authorization: " + "Bear" + "er " + TOKEN
        self.assertEqual(mask_credentials(text, (TOKEN,)), ("Authorization: [credential removed: Chronicle token]",
                                                            ["a Chronicle token"]))

    def test_both_tokens_of_a_rotation_are_caught(self):
        text = "CHRONICLE" + "_TOKENS=" + TOKEN + "," + SECOND
        masked, labels = mask_credentials(text, (TOKEN, SECOND))
        self.assertEqual(masked, "CHRONICLE_TOKENS=[credential removed: Chronicle token],"
                                 "[credential removed: Chronicle token]")
        self.assertEqual(labels, ["a Chronicle token"] * 2)
        self.assertEqual(looks_like_credential("only " + SECOND, (TOKEN, SECOND)), "a Chronicle token")

    def test_aws_secret_keys_are_caught_with_their_name(self):
        for form, text in AWS_TEXTS.items():
            with self.subTest(form=form):
                self.assertEqual(looks_like_credential(text), "an AWS secret access key")
                self.assertEqual(mask_credentials(text), (AWS_MASKED[form], ["an AWS secret access key"]))

    def test_forty_characters_without_a_name_come_through(self):
        for text in UNTOUCHED:
            with self.subTest(text=text[:30]):
                self.assertIsNone(looks_like_credential(text, (TOKEN,)))
                self.assertEqual(mask_credentials(text, (TOKEN,)), (text, []))


class RefusedTests(unittest.TestCase):
    """Records and journal entries refuse both, and nothing is written."""

    def setUp(self):
        self.ctx = make_ctx(CHRONICLE_TOKENS=TOKEN + "," + SECOND)
        self.sid = open_session(self.ctx)

    def counts(self):
        return {k: v for k, v in self.ctx.store.stats()["counts"].items() if k in ("records", "journal", "pages")}

    def assert_refused(self, label, tool, **args):
        before = self.counts()
        text = fail(self.ctx, tool, session=self.sid, **args)
        self.assertIn(f"looks like {label}; nothing was written", text)
        self.assertNotIn(TOKEN, text)
        self.assertEqual(self.counts(), before)

    def test_server_tokens_are_refused_everywhere(self):
        for where, body in {**TOKEN_TEXTS, "second token": "rotated to " + SECOND}.items():
            with self.subTest(where=where):
                self.assert_refused("a Chronicle token", "memory_record", kind="fact", text=body, source="stated")
                for kind in ("checkpoint", "handoff", "note"):
                    self.assert_refused("a Chronicle token", "journal_write", kind=kind, text=body)

    def test_aws_secret_keys_are_refused_everywhere(self):
        for form, body in AWS_TEXTS.items():
            with self.subTest(form=form):
                self.assert_refused("an AWS secret access key", "memory_record", kind="fact", text=body, source="stated")
                self.assert_refused("an AWS secret access key", "journal_write", kind="note", text=body)

    def test_commit_hashes_are_written(self):
        for i, body in enumerate(UNTOUCHED):
            with self.subTest(text=body[:30]):
                ok(self.ctx, "memory_record", session=self.sid, kind="fact", text=f"{i}: {body}", source="stated")
                ok(self.ctx, "journal_write", session=self.sid, kind="checkpoint", text=f"{i}: {body}")
        self.assertEqual(self.counts()["records"], len(UNTOUCHED))

    def test_the_import_refuses_a_server_token(self):
        store = Store(make_config().db_path, secrets=(TOKEN,))
        data = {"account_uuid": "a", "memory_files": [{
            "path": "/areas/chronicle.md", "updated_at": "2026-10-18T20:00:00+00:00",
            "content": "---\nname: chronicle\n---\n- [stated] the connector URL is " + HOST + "/t/" + TOKEN
                       + "/mcp [s:1]\n- [stated] merged as " + COMMIT + " [s:1]\n",
        }]}
        report = import_export(store, data)
        self.assertEqual((report.refused_credentials, store.stats()["counts"]["records"]), (1, 1))


class MaskedTests(unittest.TestCase):
    """Mirrored turns mask both and keep the rest of the turn."""

    def setUp(self):
        self.store = Store(make_config().db_path, secrets=(TOKEN, SECOND))
        self.store.register_session(UUID, "code", subject="chronicle")

    def turn(self, prompt, reply):
        n = self.store.record_prompt(UUID, prompt)
        self.store.record_reply(UUID, reply)
        return self.store.turns_for(UUID, n, n)[0]

    def test_server_tokens_are_masked_in_prompt_and_reply(self):
        for where, text in TOKEN_TEXTS.items():
            with self.subTest(where=where):
                turn = self.turn(text, "echoed: " + text)
                self.assertEqual(turn["prompt"], TOKEN_MASKED[where])
                self.assertEqual(turn["reply"], "echoed: " + TOKEN_MASKED[where])

    def test_aws_secret_keys_are_masked_in_prompt_and_reply(self):
        for form, text in AWS_TEXTS.items():
            with self.subTest(form=form):
                turn = self.turn(text, "echoed: " + text)
                self.assertEqual(turn["prompt"], AWS_MASKED[form])
                self.assertEqual(turn["reply"], "echoed: " + AWS_MASKED[form])

    def test_commit_hashes_come_through_untouched(self):
        for text in UNTOUCHED:
            with self.subTest(text=text[:30]):
                turn = self.turn(text, text)
                self.assertEqual((turn["prompt"], turn["reply"]), (text, text))

    def test_the_archive_keeps_the_mask(self):
        old = iso(utcnow() - timedelta(days=15))
        self.store.insert_turn("s-old", 1, TOKEN_TEXTS["path door"], AWS_TEXTS["env"], created_at=old)
        self.assertEqual(self.store.archive_turns(days=14), 1)
        with self.store.connect() as conn:
            row = conn.execute("SELECT prompt, reply FROM turns_archive WHERE session = 's-old'").fetchone()
        self.assertEqual((row["prompt"], row["reply"]), (TOKEN_MASKED["path door"], AWS_MASKED["env"]))


class StartupTests(unittest.TestCase):
    def test_the_app_hands_its_configured_tokens_to_the_store(self):
        # A store built without secrets learns them from the config when the app starts.
        config = make_config(CHRONICLE_TOKENS=TOKEN + "," + SECOND)
        store = Store(config.db_path)
        client = TestClient(create_app(config, store))
        base = {"session_id": UUID, "cwd": "/home/user/Chronicle"}
        r = client.post("/hooks/turn", headers={"Authorization": f"Bearer {TOKEN}"},
                        json={**base, "hook_event_name": "UserPromptSubmit", "prompt": TOKEN_TEXTS["path door"]})
        self.assertEqual(r.status_code, 204)
        r = client.post("/hooks/turn", headers={"X-Auth-Token": SECOND},
                        json={**base, "hook_event_name": "Stop", "last_assistant_message": "rotated to " + SECOND})
        self.assertEqual(r.status_code, 204)
        turn = store.turns_for(UUID, 1, 1)[0]
        self.assertEqual(turn["prompt"], TOKEN_MASKED["path door"])
        self.assertEqual(turn["reply"], "rotated to [credential removed: Chronicle token]")

    def test_offline_commands_read_the_tokens_when_they_are_set(self):
        path = temp_store_path()
        self.assertEqual(load({"CHRONICLE_STORE_PATH": path}, need_tokens=False).tokens, ())
        config = load({"CHRONICLE_STORE_PATH": path, "CHRONICLE_TOKENS": TOKEN}, need_tokens=False)
        self.assertEqual(config.tokens, (TOKEN,))


if __name__ == "__main__":
    unittest.main()
