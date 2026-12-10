"""What a basic install holds: the service and its web server, and no provider's SDK. Each SDK is an extra named
after its package. A Chronicle that lacks the one its provider needs still starts, calls nothing, and says which
package to install.

Stores are temporary folders only. Nothing here reaches the network: the one child process below imports the
package with every optional package blocked, builds the service and asks it for its health, in memory.
"""

import importlib.util
import io
import json
import logging
import os
import re
import subprocess
import sys
import tomllib
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

from parsica_chronicle import extras
from parsica_chronicle.__main__ import main
from parsica_chronicle.llm import sdk_missing
from parsica_chronicle.providers import PROVIDERS
from parsica_chronicle.worker import Worker

from fakes import KEY_A
from helpers import BACKGROUND, TOKEN, bare_env, make_ctx, ok, open_session, temp_store_path

ROOT = Path(__file__).resolve().parent.parent
PROJECT = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
EXTRAS = PROJECT["optional-dependencies"]
# What a missing SDK is told as, with the line that installs its extra on this computer (tests/test_extras.py
# holds the words themselves, and that they name no package index).
ANTHROPIC_MISSING = extras.not_installed("anthropic")
OPENAI_MISSING = extras.not_installed("openai")

logging.getLogger("parsica_chronicle.worker").addHandler(logging.NullHandler())
logging.getLogger("parsica_chronicle.worker").propagate = False


def names(requirements) -> set[str]:
    """The packages a list of requirements names, without their versions."""
    return {re.match(r"[A-Za-z0-9_.-]+", requirement).group(0).lower() for requirement in requirements}


def without(*packages):
    """As on an install that lacks *packages*: importlib finds none of them, and everything else as it is."""
    real = importlib.util.find_spec
    return mock.patch("importlib.util.find_spec",
                      side_effect=lambda name, *rest: None if name in packages else real(name, *rest))


class PackageTests(unittest.TestCase):
    def test_the_basic_install_holds_no_sdk(self):
        self.assertEqual(names(PROJECT["dependencies"]), {"starlette", "uvicorn", "tzdata"})

    def test_time_zone_data_comes_with_every_install(self):
        """Windows ships no time zone data, and nor does a pared-down container. Python falls back to the tzdata
        package there, so it is part of every install, on every system, and not left to the person."""
        [requirement] = [r for r in PROJECT["dependencies"] if names([r]) == {"tzdata"}]
        self.assertNotIn(";", requirement)                       # no condition: not on Windows alone
        self.assertNotIn("tzdata", {name for extra in EXTRAS.values() for name in names(extra)})
        self.assertIsNotNone(importlib.util.find_spec("tzdata"))  # and so it is in the environment the tests run in

    def test_each_sdk_is_an_extra_named_after_its_package(self):
        for spec in PROVIDERS.values():
            with self.subTest(provider=spec.name):
                self.assertEqual(names(EXTRAS[spec.sdk]), {spec.sdk})        # what the message tells a person to install

    def test_the_bedrock_extra_brings_the_sdk_with_awss_library(self):
        self.assertEqual(names(EXTRAS["bedrock"]), {"anthropic", "boto3"})

    def test_the_test_extra_holds_every_optional_sdk(self):
        self.assertLessEqual({"anthropic", "openai", "boto3"}, names(EXTRAS["test"]))

    def test_a_package_has_one_version_range_wherever_it_is_named(self):
        ranges: dict[str, set[str]] = {}
        for requirements in [PROJECT["dependencies"], *EXTRAS.values()]:
            for requirement in requirements:
                ranges.setdefault(next(iter(names([requirement]))), set()).add(requirement)
        self.assertEqual({name: found for name, found in ranges.items() if len(found) > 1}, {})


class MissingTests(unittest.TestCase):
    def test_a_missing_sdk_names_its_extra(self):
        with without("anthropic", "openai"):
            for spec in PROVIDERS.values():
                with self.subTest(provider=spec.name):
                    self.assertEqual(sdk_missing(spec.name),
                                     ANTHROPIC_MISSING if spec.sdk == "anthropic" else OPENAI_MISSING)
            self.assertIsNone(sdk_missing("none"))                           # no background work needs no package

    def test_only_the_sdk_in_use_is_asked_for(self):
        with without("openai"):
            self.assertIsNone(sdk_missing("anthropic"))
            self.assertIsNone(sdk_missing("bedrock"))
            self.assertEqual(sdk_missing("google"), OPENAI_MISSING)
        with without("anthropic"):
            self.assertIsNone(sdk_missing("openai"))
            self.assertEqual(sdk_missing("bedrock-mantle"), ANTHROPIC_MISSING)

    def test_the_worker_stays_off_and_says_what_to_install(self):
        ctx = make_ctx(**BACKGROUND, ANTHROPIC_API_KEY=KEY_A)
        worker = Worker(ctx.store, ctx.config, poll_seconds=0.05)
        self.addCleanup(worker.stop, 2)
        sid = open_session(ctx)
        ok(ctx, "memory_record", session=sid, kind="fact", text="Waiting for the package", source="stated")
        with without("anthropic"):
            worker.start()
        status = worker.status()
        self.assertEqual(status["state"], "off")
        self.assertEqual(status["reason"], f"{ANTHROPIC_MISSING}; jobs keep queuing")
        self.assertEqual([job["state"] for job in ctx.store.jobs(kind="enrich")], ["queued"])   # nothing is lost

    def test_a_fallback_on_another_provider_needs_its_sdk_too(self):
        ctx = make_ctx(CHRONICLE_PROVIDER="anthropic", CHRONICLE_FALLBACK_MODELS="openai=some-model",
                       ANTHROPIC_API_KEY=KEY_A, OPENAI_API_KEY=KEY_A)
        worker = Worker(ctx.store, ctx.config, poll_seconds=0.05)
        self.addCleanup(worker.stop, 2)
        with without("openai"):
            worker.start()
        self.assertEqual(worker.status()["reason"], f"{OPENAI_MISSING}; jobs keep queuing")


class CommandTests(unittest.TestCase):
    def setUp(self):
        self.store = temp_store_path()

    def run_command(self, *argv, **env):
        with mock.patch.dict(os.environ, {"CHRONICLE_STORE_PATH": self.store, **env}, clear=True), \
                redirect_stdout(io.StringIO()) as out, mock.patch("sys.stderr", new_callable=io.StringIO) as err:
            code = main(list(argv))
        return code, out.getvalue(), err.getvalue()

    def test_settings_says_what_to_install(self):
        with without("anthropic"):
            code, out, _err = self.run_command("settings", CHRONICLE_PROVIDER="anthropic", ANTHROPIC_API_KEY=KEY_A)
        self.assertEqual(code, 0)                                # the service would start; its worker would not
        self.assertIn("The service would start with these settings, but the background work would stay off:\n"
                      f"  {ANTHROPIC_MISSING}\n", out)
        self.assertNotIn("enrich --check", out)

    def test_settings_says_nothing_of_it_when_the_sdk_is_there(self):
        code, out, _err = self.run_command("settings", CHRONICLE_PROVIDER="anthropic", ANTHROPIC_API_KEY=KEY_A)
        self.assertEqual(code, 0)
        self.assertIn("The service would start with these settings. chronicle enrich --check", out)
        self.assertNotIn("is not installed", out)

    def test_settings_asks_for_nothing_with_the_background_work_off(self):
        with without("anthropic", "openai"):
            code, out, _err = self.run_command("settings")
        self.assertEqual(code, 0)
        self.assertIn("The background work is off: no model is called.", out)
        self.assertNotIn("is not installed", out)

    def test_saving_a_provider_says_what_to_install(self):
        with without("anthropic"):
            code, out, _err = self.run_command("provider", "anthropic")
        self.assertEqual(code, 0)
        self.assertIn("Saved CHRONICLE_PROVIDER: anthropic\n", out)          # the setting is saved all the same
        self.assertIn(f"Before it can call a model: {ANTHROPIC_MISSING}. The background work stays off until "
                      "then.\n", out)
        with without("openai"):
            code, out, _err = self.run_command("provider", "openai", "--model", "some-model")
        self.assertIn(f"Before it can call a model: {OPENAI_MISSING}.", out)

    def test_saving_says_nothing_of_it_when_the_sdk_is_there_or_not_needed(self):
        _code, out, _err = self.run_command("provider", "anthropic")
        self.assertNotIn("is not installed", out)
        with without("anthropic", "openai"):
            _code, out, _err = self.run_command("provider", "none")
        self.assertNotIn("is not installed", out)

    def test_the_enrich_command_says_what_to_install(self):
        with without("anthropic"):
            code, _out, err = self.run_command("enrich", "--check", CHRONICLE_PROVIDER="anthropic",
                                               ANTHROPIC_API_KEY=KEY_A)
        self.assertEqual((code, err), (2, f"chronicle: {ANTHROPIC_MISSING}\n"))


# A child process, so that the blocked packages are blocked from the first import on. sys.modules[name] = None makes
# every import of that package fail, as it does on an install without it.
BASIC_INSTALL = r"""
import importlib, json, pkgutil, sys
for name in ("anthropic", "openai", "boto3", "botocore", "keyring"):
    sys.modules[name] = None
import parsica_chronicle
modules = [found.name for found in pkgutil.walk_packages(parsica_chronicle.__path__, "parsica_chronicle.")]
for name in modules:
    importlib.import_module(name)
from starlette.testclient import TestClient
from parsica_chronicle.asgi import app
with TestClient(app) as client:
    health = client.get("/health", headers={"Authorization": "Bearer " + sys.argv[1]})
    body = health.json()
    print(json.dumps({"modules": len(modules), "status": health.status_code, "worker": body["worker"]["state"],
                      "reason": body["worker"]["reason"]}))
"""


class BasicInstallTests(unittest.TestCase):
    def serve(self, **extra):
        env = bare_env(PATH=os.environ.get("PATH", ""), PYTHONPATH=str(ROOT / "src"),
                       CHRONICLE_STORE_PATH=temp_store_path(), CHRONICLE_TOKENS=TOKEN, **extra)
        done = subprocess.run([sys.executable, "-c", BASIC_INSTALL, TOKEN], env=env, capture_output=True, text=True,
                              timeout=120)
        self.assertEqual(done.returncode, 0, done.stderr[-2000:])
        return json.loads(done.stdout.strip().splitlines()[-1])

    def test_every_module_imports_and_the_service_answers_with_no_sdk_installed(self):
        seen = self.serve()
        self.assertGreater(seen["modules"], 20)                  # the whole package, the engine included
        self.assertEqual((seen["status"], seen["worker"]), (200, "off"))
        self.assertIn("the background work is off", seen["reason"])

    def test_with_a_provider_set_it_still_serves_and_health_says_what_to_install(self):
        seen = self.serve(CHRONICLE_PROVIDER="anthropic", ANTHROPIC_API_KEY=KEY_A)
        self.assertEqual((seen["status"], seen["worker"]), (200, "off"))
        self.assertEqual(seen["reason"], f"{ANTHROPIC_MISSING}; jobs keep queuing")


if __name__ == "__main__":
    unittest.main()
