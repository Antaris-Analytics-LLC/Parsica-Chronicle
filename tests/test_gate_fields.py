"""Every field a write stores passes the credential gate, not only its text, and the refusal names the field.
Also the AWS secret key rule with a whitespace separator (`aws configure set`).

Every token and key below is assembled from parts; none is real and none appears whole in this file.
"""

import unittest

from parsica_chronicle.gates import first_credential, looks_like_credential, mask_credentials
from parsica_chronicle.importer import import_export
from parsica_chronicle.store import Store

from helpers import TOKEN, fail, make_config, make_ctx, ok, open_session

UUID = "0f1e2d3c-4b5a-6978-8a9b-0c1d2e3f4a5b"
HOST = "https://chronicle.example.com"
CONNECTOR_URL = HOST + "/t/" + TOKEN + "/mcp"
GITHUB = "gh" + "p_" + "F" * 36
AWS_ID = "AK" + "IA" + "Q" * 16                      # 20 characters, upper case
AWS_VALUE = "R" * 18 + "/" + "s" * 10 + "+" + "7" * 10       # 40 key characters
AWS_NAME = "aws_secret" + "_access_key"
COMMIT = "c51479d64f" + "3bc8d1c9cb" + "5257eae4bf" + "46802d1277"     # a made-up commit id
MIXED = "Mixed-Case-" + "AbCdEf0123456789" * 2     # a server token with capitals, as a rotation might bring

AWS_MASK = "[credential removed: AWS secret access key]"

# The rule now takes any case and =, : or whitespace between the name and the 40 characters.
AWS_CAUGHT = {
    "aws configure set": ("aws configure set " + AWS_NAME + " " + AWS_VALUE,
                          "aws configure set " + AWS_MASK),
    "tab": (AWS_NAME + "\t" + AWS_VALUE, AWS_MASK),
    "newline": (AWS_NAME + "\n" + AWS_VALUE + "\nnext line", AWS_MASK + "\nnext line"),
    "mixed case": ("Aws_Secret" + "_Access_Key=" + AWS_VALUE, AWS_MASK),
    "upper case with colon": ("AWS_SECRET" + "_ACCESS_KEY: " + AWS_VALUE, AWS_MASK),
}

# Sentences that only name the variable, and values that are not 40 key characters ending at a boundary.
AWS_PASSES = (
    "Set " + AWS_NAME + " in ~/.aws/credentials, never in a repository.",
    "AWS_SECRET" + "_ACCESS_KEY is read from the environment by the CLI.",
    "aws configure set " + AWS_NAME + " prompts for the value",
    "rotated " + AWS_NAME + " yesterday; merged as " + COMMIT[:7],
    AWS_NAME + " " + AWS_VALUE + "x",                 # 41 characters: not a secret access key
    AWS_NAME + " " + AWS_VALUE[:39],                  # 39 characters
)


class AwsRuleTests(unittest.TestCase):
    def test_whitespace_any_case_and_aws_configure_set_are_caught(self):
        for form, (text, masked) in AWS_CAUGHT.items():
            with self.subTest(form=form):
                self.assertEqual(looks_like_credential(text), "an AWS secret access key")
                self.assertEqual(mask_credentials(text), (masked, ["an AWS secret access key"]))

    def test_a_sentence_that_only_names_the_variable_passes(self):
        for text in AWS_PASSES:
            with self.subTest(text=text[:40]):
                self.assertIsNone(looks_like_credential(text))
                self.assertEqual(mask_credentials(text), (text, []))

    def test_both_sides_through_the_tools_and_the_mirror(self):
        ctx = make_ctx()
        sid = open_session(ctx)
        text, masked = AWS_CAUGHT["aws configure set"]
        for tool, extra in (("memory_record", {"kind": "fact", "source": "stated"}), ("journal_write", {"kind": "note"})):
            with self.subTest(tool=tool):
                reply = fail(ctx, tool, session=sid, text=text, **extra)
                self.assertIn("refused: the text field contains what looks like an AWS secret access key", reply)
        for i, sentence in enumerate(AWS_PASSES):
            ok(ctx, "journal_write", session=sid, kind="checkpoint", text=f"{i}: {sentence}")
        store = Store(make_config().db_path)
        store.register_session(UUID, "code")
        store.record_prompt(UUID, text)
        store.record_reply(UUID, AWS_PASSES[0])
        turn = store.turns_for(UUID, 1, 1)[0]
        self.assertEqual((turn["prompt"], turn["reply"]), (masked, AWS_PASSES[0]))


class FieldTests(unittest.TestCase):
    def setUp(self):
        self.ctx = make_ctx()
        self.sid = open_session(self.ctx)

    def counts(self):
        return {k: v for k, v in self.ctx.store.stats()["counts"].items() if k in ("records", "journal", "sessions")}

    def assert_refused(self, field, label, tool, **args):
        before = self.counts()
        reply = fail(self.ctx, tool, **args)
        self.assertIn(f"refused: the {field} field contains what looks like {label}; nothing was written", reply)
        for secret in (TOKEN, GITHUB, AWS_ID, AWS_VALUE):
            self.assertNotIn(secret, reply)
        self.assertEqual(self.counts(), before)

    def record(self, **args):
        return {"session": self.sid, "kind": "fact", "text": "the connector is configured", "source": "stated", **args}

    def entry(self, **args):
        return {"session": self.sid, "kind": "note", "text": "a note about the connector", **args}

    # memory_record: refs, tags, subject

    def test_record_refs(self):
        self.assert_refused("refs", "a Chronicle token", "memory_record", **self.record(refs=[CONNECTOR_URL]))
        self.assert_refused("refs", "a GitHub token", "memory_record", **self.record(refs="docs/GUIDE.md, " + GITHUB))

    def test_record_tags(self):
        self.assert_refused("tags", "a GitHub token", "memory_record", **self.record(tags=["chronicle", GITHUB]))

    def test_record_subject(self):
        self.assert_refused("subject", "a Chronicle token", "memory_record", **self.record(subject=TOKEN))

    # journal_write: tags, subject, for

    def test_entry_tags(self):
        # Tags are stored in lower case, where this access key id would no longer match: the gate checks
        # the value as it came.
        self.assert_refused("tags", "an AWS access key id", "journal_write", **self.entry(tags=[AWS_ID]))

    def test_entry_subject(self):
        self.assert_refused("subject", "a GitHub token", "journal_write", **self.entry(subject=GITHUB))

    def test_entry_for(self):
        self.assert_refused("for", "a Chronicle token", "journal_write", **self.entry(**{"for": TOKEN}))

    def test_entry_subject_taken_from_the_session(self):
        # A session row written before this gate could hold one; the entry that would copy it is refused.
        self.ctx.store.set_session_subject(self.sid, TOKEN)
        self.assert_refused("subject", "a Chronicle token", "journal_write", **self.entry())

    # memory_open: subject and surface are stored on the session

    def test_open_subject(self):
        self.assert_refused("subject", "a Chronicle token", "memory_open", subject=TOKEN)
        self.assert_refused("subject", "a Chronicle token", "memory_open", session=self.sid, subject=TOKEN)
        self.assertIsNone(self.ctx.store.get_session(self.sid)["subject"])

    def test_open_surface(self):
        self.assert_refused("surface", "an AWS access key id", "memory_open", surface=AWS_ID)

    def test_open_subject_and_surface_are_checked_as_stored(self):
        # Both are stored in lower case. As it came, this upper-case GitHub token matches no pattern;
        # lowercased, it does. A refused resume leaves the session untouched.
        upper = "GH" + "P_" + "F" * 36
        self.assertIsNone(looks_like_credential(upper))
        last_seen = self.ctx.store.get_session(self.sid)["last_seen"]
        for args in ({"subject": upper}, {"session": self.sid, "subject": upper}, {"surface": upper},
                     {"session": self.sid, "surface": upper}):
            with self.subTest(args=sorted(args)):
                field = "subject" if "subject" in args else "surface"
                self.assert_refused(field, "a GitHub token", "memory_open", **args)
                reply = fail(self.ctx, "memory_open", **args)
                self.assertNotIn(upper, reply)
                self.assertNotIn(upper.lower(), reply)
        session = self.ctx.store.get_session(self.sid)
        self.assertIsNone(session["subject"])
        self.assertEqual(session["last_seen"], last_seen)

    # the text field is named too

    def test_text_is_named(self):
        self.assert_refused("text", "a GitHub token", "journal_write", **self.entry(text="key " + GITHUB))

    def test_the_raw_value_is_checked_not_only_the_stored_one(self):
        ctx = make_ctx(CHRONICLE_TOKENS=MIXED)
        sid = open_session(ctx)
        reply = fail(ctx, "memory_record", session=sid, kind="fact", text="tagged", source="stated", tags=[MIXED])
        self.assertIn("refused: the tags field contains what looks like a Chronicle token", reply)
        self.assertEqual(ctx.store.stats()["counts"]["records"], 0)

    def test_clean_fields_are_written(self):
        ok(self.ctx, "memory_record", **self.record(
            refs=["https://github.com/example-org/chronicle/pull/4", COMMIT, "docs/GUIDE.md"],
            tags=["chronicle", "r2"], subject="chronicle"))
        ok(self.ctx, "journal_write", **self.entry(subject="lantern-guard", tags=["r3"], **{"for": "the Guard session"}))
        ok(self.ctx, "memory_open", subject="chronicle", surface="code")
        counts = self.counts()
        self.assertEqual((counts["records"], counts["journal"]), (1, 1))


class ImportTests(unittest.TestCase):
    def setUp(self):
        self.store = Store(make_config().db_path, secrets=(TOKEN,))

    def run_import(self, path, frontmatter):
        data = {"account_uuid": "a", "memory_files": [{
            "path": path, "updated_at": "2026-10-18T20:00:00+00:00",
            "content": "---\n" + frontmatter + "---\n- [stated] merged as " + COMMIT + " [s:1]\n"
                       "- [stated] the archive timer runs at 03:00 UTC [s:1]\n",
        }]}
        with self.assertLogs("parsica_chronicle.import", level="WARNING") as logs:
            report = import_export(self.store, data)
        self.assertEqual((report.refused_credentials, self.store.stats()["counts"]["records"]), (2, 0))
        joined = "\n".join(logs.output)
        self.assertNotIn(TOKEN, joined)
        self.assertNotIn(GITHUB, joined)
        return joined

    def test_import_subject(self):
        self.assertIn("the subject field", self.run_import("/areas/chronicle.md", "name: " + TOKEN + "\n"))

    def test_import_tags(self):
        self.assertIn("the tags field", self.run_import("/areas/chronicle.md", "name: chronicle\naliases: [" + GITHUB + "]\n"))

    def test_import_path(self):
        logged = self.run_import("/areas/" + TOKEN + ".md", "name: chronicle\n")
        self.assertIn("the path field", logged)
        self.assertIn("[credential removed: Chronicle token]", logged)

    def test_a_clean_file_is_imported(self):
        data = {"account_uuid": "a", "memory_files": [{
            "path": "/areas/chronicle.md", "updated_at": "2026-10-18T20:00:00+00:00",
            "content": "---\nname: chronicle\naliases: [Chronicle]\n---\n- [stated] merged as " + COMMIT + " [s:1]\n",
        }]}
        report = import_export(self.store, data)
        self.assertEqual((report.refused_credentials, report.written), (0, 1))


class HelperTests(unittest.TestCase):
    def test_first_credential_walks_lists_and_names_the_field(self):
        fields = (("text", "fine"), ("refs", [None, ["docs/GUIDE.md", CONNECTOR_URL]]), ("tags", [GITHUB]))
        self.assertEqual(first_credential(fields, (TOKEN,)), ("refs", "a Chronicle token"))
        self.assertEqual(first_credential(fields), ("tags", "a GitHub token"))
        self.assertIsNone(first_credential((("text", "fine"), ("refs", None), ("tags", []))))


if __name__ == "__main__":
    unittest.main()
