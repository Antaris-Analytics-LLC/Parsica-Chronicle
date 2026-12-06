import os
import tempfile
import unittest
import zoneinfo
from unittest import mock

from parsica_chronicle.config import ConfigError, load

from helpers import TOKEN


class ConfigTests(unittest.TestCase):
    def test_store_path_is_required(self):
        with self.assertRaises(ConfigError) as ctx:
            load({"CHRONICLE_TOKENS": TOKEN})
        self.assertIn("CHRONICLE_STORE_PATH", str(ctx.exception))

    def test_store_path_must_be_absolute(self):
        with self.assertRaises(ConfigError):
            load({"CHRONICLE_STORE_PATH": "relative/dir", "CHRONICLE_TOKENS": TOKEN})

    def test_tokens_are_required_for_the_service(self):
        with self.assertRaises(ConfigError) as ctx:
            load({"CHRONICLE_STORE_PATH": tempfile.mkdtemp()})
        self.assertIn("CHRONICLE_TOKENS", str(ctx.exception))

    def test_short_tokens_are_refused(self):
        with self.assertRaises(ConfigError):
            load({"CHRONICLE_STORE_PATH": tempfile.mkdtemp(), "CHRONICLE_TOKENS": "short"})

    def test_two_tokens_for_rotation(self):
        other = "rotation-token-" + "fedcba9876543210" * 2
        config = load({"CHRONICLE_STORE_PATH": tempfile.mkdtemp(), "CHRONICLE_TOKENS": f"{TOKEN}, {other}"})
        self.assertEqual(config.tokens, (TOKEN, other))

    def test_offline_commands_need_no_tokens(self):
        config = load({"CHRONICLE_STORE_PATH": tempfile.mkdtemp()}, need_tokens=False)
        self.assertEqual(config.tokens, ())

    def test_defaults_and_overrides(self):
        path = tempfile.mkdtemp()
        config = load({"CHRONICLE_STORE_PATH": path, "CHRONICLE_TOKENS": TOKEN})
        self.assertFalse(hasattr(config, "page_cap"))      # the working page and its cap were retired in layout 15
        self.assertEqual(config.record_cap, 2000)
        self.assertEqual(config.stretch_chars, 48_000)
        self.assertFalse(config.require_refs_on_verified)
        self.assertIsNone(config.host)                  # no built-in hostname: the service is told its own
        self.assertEqual(config.timezone, "UTC")
        self.assertEqual(str(config.db_path), os.path.join(path, "chronicle.db"))
        config = load({
            "CHRONICLE_STORE_PATH": path, "CHRONICLE_TOKENS": TOKEN, "CHRONICLE_RECORD_CAP": "4000",
            "CHRONICLE_REQUIRE_REFS_ON_VERIFIED": "true", "CHRONICLE_STRETCH_CHARS": "12000",
        })
        self.assertEqual((config.record_cap, config.stretch_chars), (4000, 12_000))
        self.assertTrue(config.require_refs_on_verified)

    def test_the_hostname_and_the_time_zone(self):
        path = tempfile.mkdtemp()
        base = {"CHRONICLE_STORE_PATH": path, "CHRONICLE_TOKENS": TOKEN}
        config = load({**base, "CHRONICLE_HOST": " Journal.Example.com ", "CHRONICLE_TIMEZONE": "Europe/Berlin"})
        self.assertEqual((config.host, config.timezone), ("journal.example.com", "Europe/Berlin"))
        self.assertEqual(load({**base, "CHRONICLE_HOST": "journal.example.com:8443"}).host, "journal.example.com:8443")
        self.assertIsNone(load({**base, "CHRONICLE_HOST": "  "}).host)
        for bad in ("https://journal.example.com", "journal.example.com/mcp", "a b", "-x.example.com"):
            with self.assertRaises(ConfigError, msg=bad):
                load({**base, "CHRONICLE_HOST": bad})
        with self.assertRaises(ConfigError):
            load({**base, "CHRONICLE_TIMEZONE": "Nowhere/Atlantis"})

    def test_a_computer_with_no_time_zone_data_still_starts_on_utc(self):
        """Windows has no time zone data of its own, and nor has a pared-down container."""
        path = tempfile.mkdtemp()
        base = {"CHRONICLE_STORE_PATH": path, "CHRONICLE_TOKENS": TOKEN}

        def no_data(name):
            raise zoneinfo.ZoneInfoNotFoundError(f"No time zone found with key {name}")

        with mock.patch("zoneinfo.ZoneInfo", no_data):
            self.assertEqual(load(base).timezone, "UTC")                              # the default needs none
            for utc in ("UTC", "utc", " Utc "):
                self.assertEqual(load({**base, "CHRONICLE_TIMEZONE": utc}).timezone, "UTC")
            with self.assertRaises(ConfigError) as caught:
                load({**base, "CHRONICLE_TIMEZONE": "Europe/Berlin"})
        said = str(caught.exception)
        self.assertIn("this computer has no time zone data to look it up in", said)   # the cause, not "a bad name"
        self.assertIn("pip install tzdata", said)
        self.assertIn("leave CHRONICLE_TIMEZONE unset, for UTC", said)

    def test_a_name_that_is_no_time_zone_is_still_said_to_be_one(self):
        path = tempfile.mkdtemp()
        with self.assertRaises(ConfigError) as caught:
            load({"CHRONICLE_STORE_PATH": path, "CHRONICLE_TOKENS": TOKEN, "CHRONICLE_TIMEZONE": "Nowhere/Atlantis"})
        self.assertIn("must be an IANA time zone such as Europe/Berlin", str(caught.exception))
        self.assertNotIn("tzdata", str(caught.exception))                             # this computer has the data

    def test_bad_numbers_and_booleans_are_errors(self):
        path = tempfile.mkdtemp()
        with self.assertRaises(ConfigError):
            load({"CHRONICLE_STORE_PATH": path, "CHRONICLE_TOKENS": TOKEN, "CHRONICLE_RECORD_CAP": "lots"})
        with self.assertRaises(ConfigError):
            load({"CHRONICLE_STORE_PATH": path, "CHRONICLE_TOKENS": TOKEN, "CHRONICLE_RECORD_CAP": "0"})
        for outside in ("11999", "120001", "many"):          # the stretch's size takes 12,000 to 120,000 characters
            with self.assertRaises(ConfigError):
                load({"CHRONICLE_STORE_PATH": path, "CHRONICLE_TOKENS": TOKEN, "CHRONICLE_STRETCH_CHARS": outside})
        with self.assertRaises(ConfigError):
            load({"CHRONICLE_STORE_PATH": path, "CHRONICLE_TOKENS": TOKEN,
                  "CHRONICLE_REQUIRE_REFS_ON_VERIFIED": "maybe"})


if __name__ == "__main__":
    unittest.main()
