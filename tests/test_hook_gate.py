"""The hooks' two stored fields pass the credential gate, raw and as stored.

A credential in session_id refuses the hook (400, nothing stored), since the id is the key. A credential
in the folder-name subject drops the subject: the session is stored without one and its turns mirror as
usual. The 400 and the log name the field, never the value.

Every token below is assembled from parts; none is real and none appears whole in this file.
"""

import unittest

from starlette.testclient import TestClient

from parsica_chronicle.app import create_app
from parsica_chronicle.gates import looks_like_credential
from parsica_chronicle.store import Store

from helpers import TOKEN, make_config

UUID = "0f1e2d3c-4b5a-6978-8a9b-0c1d2e3f4a5b"
GITHUB = "gh" + "p_" + "F" * 36
GITHUB_UPPER = "GH" + "P_" + "F" * 36              # passes as it came; caught once lowercased, as a subject is stored
MIXED = "Mixed-Case-" + "AbCdEf0123456789" * 2     # a server token with capitals: caught as it came, not lowercased

SECRETS = (TOKEN, GITHUB, GITHUB.lower(), GITHUB_UPPER, MIXED, MIXED.lower())

HOOKS = (
    ("/hooks/start", "SessionStart", {"source": "startup"}),
    ("/hooks/turn", "UserPromptSubmit", {"prompt": "hello"}),
    ("/hooks/turn", "Stop", {"last_assistant_message": "done"}),
    ("/hooks/end", "SessionEnd", {"reason": "other"}),
)


def payload(event, session_id=UUID, cwd="/home/user/Chronicle", **fields):
    return {"session_id": session_id, "transcript_path": "/home/user/.claude/projects/x/transcript.jsonl",
            "cwd": cwd, "hook_event_name": event, **fields}


class HookGateTests(unittest.TestCase):
    def setUp(self):
        self.use_tokens(TOKEN)

    def use_tokens(self, tokens):
        self.config = make_config(CHRONICLE_TOKENS=tokens)
        self.store = Store(self.config.db_path)
        self.client = TestClient(create_app(self.config, self.store))
        self.auth = {"Authorization": f"Bearer {tokens}"}

    def post(self, route, body):
        return self.client.post(route, json=body, headers=self.auth)

    def counts(self):
        counts = self.store.stats()["counts"]
        return {k: counts[k] for k in ("sessions", "turns", "jobs", "journal", "records")}

    def assert_no_secret(self, *texts):
        for text in texts:
            for secret in SECRETS:
                self.assertNotIn(secret, text)

    # session_id: the hook is refused

    def test_a_credential_in_session_id_refuses_every_hook(self):
        before = self.counts()
        for session_id, label in (("run-" + GITHUB, "a GitHub token"), ("run-" + TOKEN, "a Chronicle token")):
            for route, event, extra in HOOKS:
                with self.subTest(route=route, event=event, label=label):
                    with self.assertLogs("parsica_chronicle.hooks", "WARNING") as logs:
                        response = self.post(route, payload(event, session_id=session_id, **extra))
                    self.assertEqual(response.status_code, 400)
                    self.assertEqual(response.json()["error"],
                                     f"refused: the session_id field contains what looks like {label}; nothing was stored")
                    self.assertIn(f"the session_id field contains what looks like {label}", "\n".join(logs.output))
                    self.assert_no_secret(response.text, "\n".join(logs.output))
        self.assertEqual(self.counts(), before)

    def test_session_id_is_checked_as_it_came(self):
        # A server token with capitals, by exact value: session ids are stored as they came (trimmed only).
        self.use_tokens(MIXED)
        with self.assertLogs("parsica_chronicle.hooks", "WARNING") as logs:
            response = self.post("/hooks/turn", payload("UserPromptSubmit", session_id=f"  {MIXED}  ", prompt="hi"))
        self.assertEqual(response.status_code, 400)
        self.assertIn("the session_id field contains what looks like a Chronicle token", response.json()["error"])
        self.assert_no_secret(response.text, "\n".join(logs.output))
        self.assertEqual(self.counts()["sessions"], 0)

    # the folder-name subject: dropped, the session and its turns stored as usual

    def assert_subject_dropped(self, cwd, first_route="/hooks/start"):
        with self.assertLogs("parsica_chronicle.hooks", "WARNING") as logs:
            if first_route == "/hooks/start":
                start = self.post("/hooks/start", payload("SessionStart", cwd=cwd, source="startup"))
                self.assertEqual(start.status_code, 200)
                context = start.json()["hookSpecificOutput"]["additionalContext"]
                self.assertIn(f"Chronicle session for this Claude Code session: {UUID}, no subject. ", context)
                self.assertNotIn(", subject ", context.split("\n")[0])
                self.assert_no_secret(context)
            prompt = self.post("/hooks/turn", payload("UserPromptSubmit", cwd=cwd, prompt="what changed?"))
            reply = self.post("/hooks/turn", payload("Stop", cwd=cwd, last_assistant_message="the gate"))
        self.assertEqual((prompt.status_code, reply.status_code), (204, 204))
        log_text = "\n".join(logs.output)
        self.assertIn("the subject field (the folder name) contains what looks like", log_text)
        self.assertIn("the session is stored without a subject", log_text)
        self.assert_no_secret(log_text)

        session = self.store.get_session(UUID)
        self.assertIsNotNone(session)
        self.assertIsNone(session["subject"])
        self.assertEqual(session["surface"], "code")
        self.assertEqual(session["turn_count"], 1)
        with self.store.connect() as conn:
            row = conn.execute("SELECT prompt, reply FROM turns WHERE session = ? AND n = 1", (UUID,)).fetchone()
        self.assertEqual((row["prompt"], row["reply"]), ("what changed?", "the gate"))

    def test_a_credential_in_the_folder_name_drops_the_subject(self):
        self.assert_subject_dropped("/home/user/" + GITHUB)

    def test_a_turn_hook_that_registers_the_session_drops_the_subject_too(self):
        self.assert_subject_dropped("C:\\Users\\sam\\" + GITHUB, first_route="/hooks/turn")

    def test_the_folder_name_is_checked_as_stored(self):
        # As it came, this upper-case GitHub token matches no pattern; lowercased, as a subject is stored, it does.
        self.assertIsNone(looks_like_credential(GITHUB_UPPER))
        self.assertEqual(looks_like_credential(GITHUB_UPPER.lower()), "a GitHub token")
        self.assert_subject_dropped("/srv/" + GITHUB_UPPER)

    def test_the_folder_name_is_checked_as_it_came(self):
        # A server token with capitals matches by exact value only as it came; the stored form is lowercased.
        self.use_tokens(MIXED)
        self.assert_subject_dropped("/srv/" + MIXED)

    def test_a_clean_folder_name_is_kept(self):
        response = self.post("/hooks/start", payload("SessionStart", source="startup"))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.store.get_session(UUID)["subject"], "chronicle")


if __name__ == "__main__":
    unittest.main()
