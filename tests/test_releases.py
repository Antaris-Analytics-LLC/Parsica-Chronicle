"""No update ends a key or asks for the token. Held here on every release, two ways.

The first runs everywhere. tests/releases/ keeps a folder of each release: its store as text, its settings file
and its keys by number, written by that release's own code (tools/release_fixture.py). This version is started on
the last release's folder, a minute after it was made and with nobody there to ask, and every key that was open
still opens the service, a connector that had not called for 200 days among them.

The second runs the last release's own code, where a copy of it is at hand: the environment variable
CHRONICLE_LAST_RELEASE_SRC names the src folder of one, and the workflow's job for it fetches the release by its
tag. This version writes a store folder with everything it writes, the last release starts on it and every key
works, and this version starts on it again. Then the other way round.

When a version is exported, its folder is made, LAST_RELEASE below is moved to it, and the next version takes
the number after it. The suite fails until it has: a version that still carries the last release's number, or one
before it, does not pass (TheVersionNumberTests).
"""

from __future__ import annotations

import base64
import hashlib
import io
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from contextlib import closing, redirect_stdout
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from starlette.testclient import TestClient

import parsica_chronicle
from parsica_chronicle import backup, local, oauth, settings
from parsica_chronicle.__main__ import main as cli
from parsica_chronicle.app import create_app
from parsica_chronicle.store import SCHEMA_VERSION, iso, parse_iso

from helpers import make_config, temp_store_path

LAST_RELEASE = "1.0.0b1"
ROOT = Path(__file__).resolve().parent.parent
RELEASES = Path(__file__).resolve().parent / "releases"
STEPS = Path(__file__).resolve().parent / "release_steps.py"
LAST_SRC = os.environ.get("CHRONICLE_LAST_RELEASE_SRC", "").strip()
MUST_RUN = os.environ.get("CHRONICLE_LAST_RELEASE_REQUIRED", "").strip() not in ("", "0")
PING = {"jsonrpc": "2.0", "id": 1, "method": "ping"}
# Every time the key tables keep. A folder is laid out as if it had been made a minute ago, by moving them all.
TIMES = {"oauth_clients": ("created_at", "last_seen"), "oauth_grants": ("approved_at", "revoked_at"),
         "oauth_tokens": ("expires_at", "created_at", "used_at", "replaced_at", "last_used_at")}


def made_up(release: str, number: int, length: int = 43) -> str:
    """The made-up value with this number, for this release: the same few lines as tools/release_fixture.py, which
    put it in the place of the system's random values while the release's code wrote the folder."""
    text = ""
    part = 0
    while len(text) < length:
        seed = f"Parsica Chronicle {release}, a made-up value for the release tests: {number}.{part}"
        text += base64.urlsafe_b64encode(hashlib.sha256(seed.encode("utf-8")).digest()).decode("ascii").rstrip("=")
        part += 1
    return text[:length]


def order(version: str) -> tuple:
    """A version number as something that sorts the way releases follow each other: 1.0.0b1, 1.0.0b2, 1.0.0rc1,
    1.0.0, 1.0.1. One it cannot read is an error, not a guess."""
    found = re.fullmatch(r"(\d+(?:\.\d+)*)(?:(a|b|rc)(\d+))?", version)
    if found is None:
        raise ValueError(f"{version!r} is not a version number these tests can put in order")
    numbers = [int(part) for part in found.group(1).split(".")]
    while len(numbers) > 1 and numbers[-1] == 0:            # 1.0 and 1.0.0 are one version
        numbers.pop()
    return tuple(numbers), {"a": 0, "b": 1, "rc": 2, None: 3}[found.group(2)], int(found.group(3) or 0)


def lay_out(release: str) -> tuple[Path, dict, str]:
    """A store folder as that release left it one minute ago: the store made again from its text, its settings
    file, and its token in the file local mode keeps it in. Returns the folder, what the release's folder says it
    holds, and the token."""
    source = RELEASES / f"v{release}"
    about = json.loads((source / "fixture.json").read_text(encoding="utf-8"))
    folder = Path(temp_store_path())
    since = datetime.now(timezone.utc) - timedelta(minutes=1) - parse_iso(about["made_at"])
    with closing(sqlite3.connect(folder / backup.STORE_FILE)) as conn:
        conn.executescript((source / "store.sql").read_text(encoding="utf-8"))
        for table, columns in TIMES.items():
            for column in columns:
                for rowid, value in conn.execute(f"SELECT rowid, {column} FROM {table} WHERE {column} IS NOT NULL "
                                                 f"AND {column} < '9999'").fetchall():
                    conn.execute(f"UPDATE {table} SET {column} = ? WHERE rowid = ?",
                                 (iso(parse_iso(value) + since), rowid))
        conn.commit()
    shutil.copyfile(source / "settings.json", folder / settings.FILE)
    token = made_up(release, about["token"]["number"])
    (folder / about["token"]["file"]).write_text(token + about["token"]["ends_with"], encoding="utf-8", newline="")
    for name in (settings.FILE, about["token"]["file"]):
        os.chmod(folder / name, 0o600)
    return folder, about, token


class TheVersionNumberTests(unittest.TestCase):
    def test_this_version_is_not_the_last_release_and_comes_after_it(self):
        """Two versions with one number cannot be told apart: not by the plugin, which holds the program to its own
        number, not by a person reading which one runs, and not by these tests, which would hold a release against
        itself. So the number moves in the change that moves LAST_RELEASE, and nothing passes until it has."""
        this = parsica_chronicle.__version__
        self.assertNotEqual(this, LAST_RELEASE, "this version still carries the last release's number")
        self.assertGreater(order(this), order(LAST_RELEASE), f"{this} does not come after {LAST_RELEASE}")

    def test_version_numbers_are_put_in_the_order_releases_follow_each_other(self):
        row = ["0.9.9", "1.0.0a1", "1.0.0a2", "1.0.0b1", "1.0.0b2", "1.0.0b10", "1.0.0rc1", "1.0.0", "1.0.1b1",
               "1.0.1", "1.1", "1.10.0", "2.0.0b1"]
        self.assertEqual(sorted(reversed(row), key=order), row)
        self.assertEqual(order("1.0"), order("1.0.0"))
        for unreadable in ("", "1.0.0b", "1.0.0.dev1", "v1.0.0", "1.0.0-b2", "1.0.0b2 "):
            with self.subTest(version=unreadable), self.assertRaises(ValueError):
                order(unreadable)


class TheFolderOfTheLastReleaseTests(unittest.TestCase):
    """What tests/releases/ keeps of the last release is what its script wrote, and holds no key."""

    def setUp(self):
        self.source = RELEASES / f"v{LAST_RELEASE}"
        self.about = json.loads((self.source / "fixture.json").read_text(encoding="utf-8"))

    def test_the_last_release_has_its_folder_and_only_releases_have_one(self):
        self.assertEqual(sorted(path.name for path in self.source.iterdir()),
                         ["fixture.json", "settings.json", "store.sql"])
        self.assertEqual((self.about["release"], self.about["made_by"]),
                         (LAST_RELEASE, "tools/release_fixture.py, with this release's own code on the path"))
        for path in RELEASES.iterdir():
            self.assertRegex(path.name, r"^v\d+\.\d+\.\d+(?:(?:a|b|rc)\d+)?$")
            self.assertEqual(json.loads((path / "fixture.json").read_text(encoding="utf-8"))["release"],
                             path.name[1:])

    def test_the_workflow_fetches_this_release_by_its_tag_and_its_job_cannot_pass_without_it(self):
        workflow = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
        job = workflow[workflow.index("\n  last-release:\n"):]
        self.assertIn("""release="$(sed -n 's/^LAST_RELEASE = "\\(.*\\)"$/\\1/p' tests/test_releases.py)\"""", job)
        self.assertIn('git clone --depth 1 --branch "v$release" '
                      'https://github.com/Antaris-Analytics-LLC/Parsica-Chronicle.git "$RUNNER_TEMP/last-release"', job)
        self.assertIn("run: python -m unittest -v test_releases\n", job)
        self.assertIn("CHRONICLE_LAST_RELEASE_SRC: ${{ runner.temp }}/last-release/src\n", job)
        self.assertIn('CHRONICLE_LAST_RELEASE_REQUIRED: "1"\n', job)
        source = Path(__file__).read_text(encoding="utf-8")         # the line the job reads the tag from
        self.assertEqual(source.count(f'\nLAST_RELEASE = "{LAST_RELEASE}"\n'), 1)

    def test_the_store_holds_each_keys_hash_and_no_key_and_the_numbers_give_the_keys(self):
        text = (self.source / "store.sql").read_text(encoding="utf-8")
        folder, about, token = lay_out(LAST_RELEASE)
        with closing(sqlite3.connect(folder / backup.STORE_FILE)) as conn:
            self.assertEqual(conn.execute("PRAGMA integrity_check").fetchall(), [("ok",)])
            held = dict(conn.execute("SELECT t.hash, c.name || ' ' || t.kind FROM oauth_tokens t JOIN oauth_grants g "
                                     "ON g.id = t.grant_id JOIN oauth_clients c ON c.id = g.client_id"))
            layout = int(conn.execute("SELECT value FROM meta WHERE key = 'schema_version'").fetchone()[0])
        self.assertEqual(layout, about["layout"])
        self.assertLessEqual(layout, SCHEMA_VERSION)
        self.assertEqual(len(about["connectors"]), 4)
        for connector in about["connectors"]:
            for kind in ("access", "refresh"):
                key = made_up(LAST_RELEASE, connector[kind])
                self.assertEqual(held[oauth.token_hash(key)], f"{connector['name']} {kind}")
                self.assertNotIn(key, text)
        self.assertNotIn(token, text)
        self.assertNotIn(token, (self.source / "settings.json").read_text(encoding="utf-8"))
        self.assertEqual(sorted((c["name"], c["unused_days"], c["open"]) for c in about["connectors"]),
                         [("An old connector", 200, True), ("ChatGPT", 0, True), ("Claude", 89, True),
                          ("Ended by hand", 0, False)])

    def test_its_settings_file_is_one_this_version_reads(self):
        folder, _about, _token = lay_out(LAST_RELEASE)
        saved, skipped = settings.read_all(folder)
        self.assertEqual((saved["CHRONICLE_PROVIDER"], saved[settings.LOCAL]["token"], list(skipped)),
                         ("none", "file", []))


class StartOnTheLastReleaseTests(unittest.TestCase):
    """This version, started on the folder the last release left: no key ends, and nothing asks for the token."""

    def setUp(self):
        self.folder, self.about, self.token = lay_out(LAST_RELEASE)
        self.files = {name: (self.folder / name).read_bytes() for name in (settings.FILE, local.TOKEN_FILE)}
        rounds = mock.patch.object(oauth, "MARK_ROUNDS", 1000)
        rounds.start()
        self.addCleanup(rounds.stop)
        for asking in ("builtins.input", "getpass.getpass"):        # nobody is there to ask
            patcher = mock.patch(asking, side_effect=AssertionError("the start asked for something"))
            patcher.start()
            self.addCleanup(patcher.stop)

    def start(self):
        """The service of this version, started on the folder with the token local mode kept for it."""
        self.assertEqual(local.read_token(self.folder), self.token)
        app = create_app(make_config(str(self.folder), CHRONICLE_TOKENS=self.token))
        client = TestClient(app, follow_redirects=False)
        client.__enter__()
        self.addCleanup(client.__exit__, None, None, None)
        return app, client

    def opens(self, client, connector: dict) -> bool:
        key = made_up(LAST_RELEASE, connector["access"])
        return client.post("/mcp", json=PING, headers={"Authorization": f"Bearer {key}"}).status_code == 200

    def by(self) -> dict[str, str | None]:
        with closing(sqlite3.connect(self.folder / backup.STORE_FILE)) as conn:
            return dict(conn.execute("SELECT c.name, g.revoked_by FROM oauth_grants g JOIN oauth_clients c "
                                     "ON c.id = g.client_id"))

    def test_every_key_that_was_open_still_opens_the_service_and_no_grant_ends(self):
        with self.assertLogs("parsica_chronicle.oauth", level="INFO") as logs:
            app, client = self.start()
        self.assertFalse([line for line in logs.output if not line.startswith("INFO")], logs.output)
        self.assertIn("oauth: keys now end after 90 days with no call. For the 3 open now, the 90 days count from "
                      "now.", "\n".join(logs.output))
        self.assertEqual(self.by(), {"ChatGPT": None, "Claude": None, "An old connector": None,
                                     "Ended by hand": "operator"})
        with self.assertLogs("parsica_chronicle.oauth", level="INFO"):          # the ended key, presented
            for connector in self.about["connectors"]:      # one unused for 89 days and one for 200 among them
                with self.subTest(connector=connector["name"]):
                    self.assertEqual(self.opens(client, connector), connector["open"])
        self.assertEqual(client.post("/mcp", json=PING, headers={"Authorization": f"Bearer {self.token}"}).status_code,
                         200)
        health = client.get("/health", headers={"X-Auth-Token": self.token}).json()
        self.assertEqual(health["oauth"], {"clients": 4, "grants_active": 3, "grants_revoked": 1, "idle_days": 90})
        self.assertIsNotNone(app.state.store.get_record(self.about["record"]))
        self.assertIsNotNone(app.state.store.get_journal(self.about["journal"]))

    def test_the_token_file_and_the_settings_are_as_they_were_and_nothing_was_put_beside_them(self):
        before = sorted(path.name for path in self.folder.iterdir())
        with self.assertLogs("parsica_chronicle.oauth", level="INFO"):
            self.start()
        for name, held in self.files.items():
            self.assertEqual((self.folder / name).read_bytes(), held, name)
        self.assertEqual(local.read_token(self.folder), self.token)
        added = sorted(set(path.name for path in self.folder.iterdir()) - set(before))
        self.assertEqual([name for name in added if not name.startswith(backup.STORE_FILE)], [])
        self.assertFalse(settings.optional_path(self.folder).exists())

    def test_the_days_of_a_key_count_from_this_start_and_a_later_start_does_not_start_them_again(self):
        with self.assertLogs("parsica_chronicle.oauth", level="INFO"):
            app, client = self.start()
        days, since = oauth.idle_rule(app.state.store)
        self.assertEqual(days, 90)
        self.assertLess(abs((datetime.now(timezone.utc) - parse_iso(since)).total_seconds()), 60)
        out = io.StringIO()
        with redirect_stdout(out):
            self.assertEqual(cli(["oauth", "list", "--store", str(self.folder)]), 0)
        ends = oauth.day(iso(parse_iso(since) + timedelta(days=90)))
        old = [line for line in out.getvalue().splitlines() if "active, ends" in line]
        self.assertEqual(len(old), 3)
        self.assertEqual(len([line for line in old if oauth.day(line.split("active, ends ")[1].split(" unless")[0])
                              == ends]), 3)                         # each of them, the old one too, in 90 days
        client.__exit__(None, None, None)
        with self.assertNoLogs("parsica_chronicle.oauth", level="INFO"):        # the next start: nothing to say
            again, _client = self.start()
        self.assertEqual(oauth.idle_rule(again.state.store), (days, since))
        self.assertEqual(sum(by is None for by in self.by().values()), 3)

    def test_this_versions_setting_commands_leave_a_settings_file_the_last_release_knew_every_name_of(self):
        """Without the last release's code at hand, by its names: what it takes in settings.json is pinned in
        test_settings.py. With its code, LastReleasesOwnCodeTests starts it on the file."""
        from test_settings import LAST_RELEASE_TAKES

        with redirect_stdout(io.StringIO()), mock.patch("parsica_chronicle.extras.install", return_value=(True, "")):
            for words in (["provider", "anthropic"], ["model", "claude-haiku-4-5"], ["provider", "none"],
                          ["copies", "on"]):
                self.assertEqual(cli([*words, "--store", str(self.folder)]), 0, words)
        written = json.loads((self.folder / settings.FILE).read_text(encoding="utf-8"))
        self.assertLessEqual(set(written), set(LAST_RELEASE_TAKES))
        self.assertTrue(settings.optional_path(self.folder).exists())       # where what it would refuse went
        with self.assertLogs("parsica_chronicle.oauth", level="INFO"):
            _app, client = self.start()
        self.assertTrue(self.opens(client, self.about["connectors"][0]))


class LastReleasesOwnCodeTests(unittest.TestCase):
    """The last release's own code and this version's, each started on what the other wrote. It runs where
    CHRONICLE_LAST_RELEASE_SRC names the src folder of a copy of the last release, as the workflow's job for it
    does, with CHRONICLE_LAST_RELEASE_REQUIRED set so that a run without the copy fails and is not passed over."""

    THIS = str(ROOT / "src")

    def setUp(self):
        if not LAST_SRC:
            if MUST_RUN:
                self.fail("CHRONICLE_LAST_RELEASE_REQUIRED is set, and CHRONICLE_LAST_RELEASE_SRC names no copy of "
                          "the last release's code")
            self.skipTest("the last release's own code is not here: CHRONICLE_LAST_RELEASE_SRC names the src folder "
                          "of a copy of it")
        self.work = Path(tempfile.mkdtemp(prefix="chronicle-release-"))
        self.addCleanup(shutil.rmtree, self.work, True)
        self.folder, self.keys = self.work / "store", self.work / "keys.json"

    def step(self, src: str, *words: str) -> subprocess.CompletedProcess:
        """One step, in a process of its own with only that version's code on its path."""
        env = {name: value for name, value in os.environ.items() if not name.startswith(("CHRONICLE_", "PYTHON"))}
        env.update(PYTHONPATH=src, HOME=str(self.work), USERPROFILE=str(self.work))
        return subprocess.run([sys.executable, str(STEPS), *words], env=env, capture_output=True, text=True,
                              timeout=300)

    def done(self, src: str, *words: str) -> str:
        ran = self.step(src, *words, str(self.folder), str(self.keys))
        said = ran.stdout + ran.stderr
        held = json.loads(self.keys.read_text(encoding="utf-8")) if self.keys.is_file() else {"connectors": []}
        for secret in [held.get("token"), *(one["key"] for one in held["connectors"])]:
            self.assertNotIn(secret or "no secret yet", said)       # no step prints a key or the token
        self.assertEqual(ran.returncode, 0, said[-3000:])
        return ran.stdout

    def test_the_copy_named_is_the_last_release_and_not_this_version(self):
        self.assertEqual(self.step(LAST_SRC, "version").stdout.strip(), LAST_RELEASE)
        self.assertNotEqual(Path(LAST_SRC).resolve(), Path(self.THIS).resolve())

    def test_the_last_release_starts_on_what_this_version_writes_and_every_key_works(self):
        wrote = self.done(self.THIS, "write")
        self.assertIn("Approved since the copy: opens the service", wrote)      # this version's restore kept it
        self.assertTrue(settings.optional_path(self.folder).exists())           # and what it writes beside the file
        for src in (LAST_SRC, self.THIS, LAST_SRC):                 # back a version, forward again, and back
            said = self.done(src, "check")
            self.assertEqual(said.count(", as before"), 4, said)
            self.assertNotIn("NOT as before", said)

    def test_a_note_this_version_left_does_not_outlive_what_the_last_release_saved_after_it(self):
        """This version switches the background work off and notes, beside settings.json, which provider the saved
        model was for. The last release does not look there. It goes on to another provider with a model of its
        own and switches off again. Back on this version the note is about settings that are gone: it is skipped
        and said, the provider it named does not get the other one's model, and every key still works."""
        self.done(self.THIS, "write")
        self.assertEqual(settings.read_all(self.folder)[0]["saved_for"], "anthropic")
        self.done(LAST_SRC, "resave")
        saved, skipped = settings.read_all(self.folder)
        self.assertEqual((saved.get("saved_for"), saved["CHRONICLE_MODEL"]), (None, "a-model-of-openais"))
        self.assertEqual(skipped, (f"saved_for in {settings.optional_path(self.folder)} was saved with other "
                                   f"settings than {settings.path(self.folder)} holds now, so it is skipped.",))
        with redirect_stdout(io.StringIO()) as out, mock.patch("parsica_chronicle.extras.install",
                                                               return_value=(True, "")):
            self.assertEqual(cli(["provider", "anthropic", "--store", str(self.folder)]), 0)
        self.assertNotIn("Kept", out.getvalue())
        self.assertNotIn("CHRONICLE_MODEL", settings.read(self.folder))
        self.assertFalse(settings.optional_path(self.folder).exists())
        self.assertNotIn("NOT as before", self.done(self.THIS, "check"))

    def test_this_version_starts_on_what_the_last_release_writes_and_every_key_works(self):
        wrote = self.done(LAST_SRC, "write")
        self.assertEqual(wrote.count("opens the service"), 2, wrote)
        for src in (self.THIS, LAST_SRC, self.THIS):                # the update, back a version, and the update again
            said = self.done(src, "check")
            self.assertEqual(said.count(", as before"), 4, said)
            self.assertNotIn("NOT as before", said)


if __name__ == "__main__":
    unittest.main()
