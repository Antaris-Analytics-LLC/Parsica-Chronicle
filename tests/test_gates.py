import unittest

from parsica_chronicle.gates import (
    JACCARD_THRESHOLD, alike, find_duplicate, flatten, jaccard, looks_like_credential, normalize, words,
)
from parsica_chronicle.store import Store

from helpers import make_config


def fake(prefix: str, body_char: str, length: int) -> str:
    """Assemble a credential-shaped string from parts; nothing here is a real secret."""
    return prefix + body_char * length


class CredentialGateTests(unittest.TestCase):
    def test_api_keys_and_tokens_are_caught(self):
        cases = {
            fake("sk-ant-api03-", "A", 40): "an Anthropic API key",
            fake("sk-proj-", "B", 40): "an OpenAI project key",
            fake("sk-", "C", 32): "an sk- API key",
            fake("hf_", "D", 30): "a Hugging Face token",
            fake("eyJ", "E", 60): "a JWT",
            fake("ghp_", "F", 36): "a GitHub token",
            fake("github_pat_", "G", 40): "a GitHub fine-grained token",
            "AKIA" + "Q" * 16: "an AWS access key id",
            fake("xoxb-", "1", 24): "a Slack token",
            "Authorization: Bearer " + "H" * 40: "a bearer token",
            "token=" + "I" * 40: "a token assignment",
            "password: " + "J" * 12: "a password assignment",
            "-----BEGIN PRIVATE KEY-----": "a private key",
        }
        for text, label in cases.items():
            with self.subTest(label=label):
                self.assertEqual(looks_like_credential("note: " + text + " end"), label)

    def test_ordinary_text_passes(self):
        for text in (
            "The dev site runs on AWS under dev.storefront.example",
            "Sam prefers one long chat per topic",
            "the token travels as a network secret on the cloud environment",
            "password rotation happens quarterly",
            "skills live under .claude/skills",
        ):
            with self.subTest(text=text):
                self.assertIsNone(looks_like_credential(text))


class NormalizeTests(unittest.TestCase):
    def test_flatten_collapses_whitespace(self):
        self.assertEqual(flatten("  a\n\n b\t c  "), "a b c")

    def test_normalize_is_case_and_period_blind(self):
        self.assertEqual(normalize("The Dev Site."), normalize("the dev site"))
        self.assertNotEqual(normalize("the service works"), normalize("the service does not work"))

    def test_words_drop_stopwords_and_short_tokens(self):
        self.assertEqual(words("The cat is on the mat, ok?"), {"cat", "mat"})
        self.assertIn("not", words("the service does not work"))
        self.assertEqual(words("It deploys; they deployed 3 of v2"), {"deploi", "3", "v2"})     # stems; figures stay

    def test_alike_is_zero_across_a_negation_or_a_figure(self):
        long = "the nightly backup of the store to the second region finished and was checked by hand"
        self.assertEqual(alike(long, long + " again"), jaccard(words(long), words(long + " again")))
        self.assertGreaterEqual(alike(long, long + " again"), JACCARD_THRESHOLD)
        for other in (long.replace("finished", "never finished"), long.replace("was checked", "wasn't checked"),
                      long.replace("was checked", "was not checked"), long + " 3 times", long.replace("second", "2nd")):
            with self.subTest(other=other):
                self.assertEqual(alike(long, other), 0.0)
        self.assertEqual(alike("the cap is 10 records for one stretch", "the cap is 20 records for one stretch"), 0.0)

    def test_jaccard(self):
        self.assertEqual(jaccard({"a", "b"}, {"a", "b"}), 1.0)
        self.assertEqual(jaccard({"a"}, {"b"}), 0.0)
        self.assertEqual(jaccard(set(), {"b"}), 0.0)
        self.assertAlmostEqual(jaccard({"a", "b", "c"}, {"a", "b"}), 2 / 3)


class DuplicateTests(unittest.TestCase):
    def setUp(self):
        self.store = Store(make_config().db_path)

    def write(self, text: str) -> str:
        return self.store.insert_record(kind="fact", text=text, text_norm=normalize(text), source="stated")

    def test_exact_duplicate_after_normalization(self):
        rid = self.write("The dev site runs on AWS under dev.storefront.example")
        dup = find_duplicate(self.store, "the dev site runs on AWS under dev.storefront.example.")
        self.assertIsNotNone(dup)
        self.assertEqual((dup.how, dup.record_id), ("exact", rid))

    def test_fuzzy_duplicate_at_threshold(self):
        base = "Chronicle keeps records journal entries sessions pages and turns in one SQLite file on AWS"
        rid = self.write(base)
        near = base + " today"
        self.assertGreaterEqual(jaccard(words(base), words(near)), JACCARD_THRESHOLD)
        dup = find_duplicate(self.store, near)
        self.assertIsNotNone(dup)
        self.assertEqual((dup.how, dup.record_id), ("fuzzy", rid))

    def test_negation_is_not_a_duplicate(self):
        self.write("the restore test passed on the fresh instance after the backup")
        dup = find_duplicate(self.store, "the restore test did not pass on the fresh instance after the backup")
        self.assertIsNone(dup)

    def test_a_long_text_and_its_negation_are_two_records(self):
        base = ("the restore test passed on the fresh instance after the backup was copied to the second region "
                "and the indexes were rebuilt from the tables")
        self.write(base)
        self.assertIsNone(find_duplicate(self.store, base.replace("passed", "never passed")))
        self.assertIsNone(find_duplicate(self.store, base.replace("were rebuilt", "weren't rebuilt")))
        self.assertIsNotNone(find_duplicate(self.store, base + " today"))

    def test_another_figure_is_another_fact(self):
        base = "the worker retries a failed job after 3 minutes and then gives up and leaves it on the failed list"
        rid = self.write(base)
        self.assertIsNone(find_duplicate(self.store, base.replace("3 minutes", "5 minutes")))
        dup = find_duplicate(self.store, base.replace("gives up", "simply gives up"))
        self.assertEqual((dup.how, dup.record_id), ("fuzzy", rid))

    def test_different_text_is_not_a_duplicate(self):
        self.write("Caddy ends TLS and hands every request to the service")
        self.assertIsNone(find_duplicate(self.store, "the import never writes to the journal"))


if __name__ == "__main__":
    unittest.main()
