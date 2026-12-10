"""The Claude Code plugin: its manifest, its hooks and their launcher, the setup skill, and the setup tool the skill
runs (skills/setup/chronicle_setup.py).

Nothing here installs anything or reaches the network. Every program the setup tool runs (each Python, pip,
chronicle and claude) is a stand-in that answers as the real one does, in temporary home folders. The hook launcher
runs in bash against made-up program folders. One class starts the real service on this computer's loopback
address, 127.0.0.1, and runs the launcher against it; nothing leaves the computer.
"""

import ast
import importlib.util
import io
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import tomllib
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

import parsica_chronicle
from parsica_chronicle import backup, extras, fly, local, remote
from parsica_chronicle.__main__ import main

from helpers import bare_env, joined, like_a_private_folder

ROOT = Path(__file__).resolve().parent.parent
PLUGIN = json.loads((ROOT / ".claude-plugin" / "plugin.json").read_text(encoding="utf-8"))
HOOKS = json.loads((ROOT / "hooks" / "hooks.json").read_text(encoding="utf-8"))
LAUNCHER = ROOT / "hooks" / "chronicle-hook.sh"
SKILL = ROOT / "skills" / "setup" / "SKILL.md"
TOOL = ROOT / "skills" / "setup" / "chronicle_setup.py"
BASH = shutil.which("bash")
NOTICE = ("Parsica Chronicle's Claude Code plugin is installed, but Chronicle is not set up on this computer yet, so "
          "this session has no shared journal. If the person wants it, they can ask to set up Chronicle.")

_spec = importlib.util.spec_from_file_location("chronicle_setup", TOOL)
setup_tool = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(setup_tool)


# ---------------------------------------------------------------------- the manifest and the hooks

class ManifestTests(unittest.TestCase):
    def test_the_plugin_is_named_and_versioned_as_the_package(self):
        project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
        self.assertEqual(PLUGIN["name"], "parsica-chronicle")
        self.assertEqual(PLUGIN["version"], parsica_chronicle.__version__)
        self.assertEqual(PLUGIN["version"], project["version"])
        self.assertEqual(PLUGIN["license"], project["license"])

    def test_setup_connects_the_tool_server_so_the_plugin_declares_none(self):
        # Claude Code starts a plugin's tool server with no shell, where bash cannot be counted on (Windows). Setup
        # connects it instead, by the program folder's own Python, which works the same on every system.
        self.assertNotIn("mcpServers", PLUGIN)
        self.assertFalse((ROOT / ".mcp.json").exists())


class ClaudeListTests(unittest.TestCase):
    """Claude Code's list file, .claude-plugin/marketplace.json (Claude Code's marketplace reference): this
    repository lists itself, as it does for Codex in .agents/plugins/marketplace.json, so that Claude Code adds the
    repository by its name and keeps the plugin installed, where --plugin-dir loads it for one session."""

    def setUp(self):
        self.listed = json.loads((ROOT / ".claude-plugin" / "marketplace.json").read_text(encoding="utf-8"))
        self.codex = json.loads((ROOT / ".agents" / "plugins" / "marketplace.json").read_text(encoding="utf-8"))

    def test_it_lists_this_plugin_alone_at_the_repositorys_root(self):
        self.assertEqual(sorted(self.listed), ["description", "name", "owner", "plugins"])     # every key is one read
        [entry] = self.listed["plugins"]
        self.assertEqual(entry, {"name": PLUGIN["name"], "source": "./"})    # installed by the manifest's own name
        self.assertEqual(self.listed["owner"], {"name": PLUGIN["author"]["name"]})
        self.assertTrue(self.listed["description"].strip())

    def test_its_name_is_the_codex_lists_and_one_claude_code_takes(self):
        name = self.listed["name"]
        self.assertEqual(name, self.codex["name"])
        self.assertRegex(name, r"^[a-z0-9][a-z0-9._-]*$")                   # letters, digits, ., _ and -
        self.assertNotIn("..", name)
        for word in ("claude", "anthropic", "official", "inline", "builtin"):    # names Claude Code keeps or refuses
            with self.subTest(word=word):
                self.assertNotIn(word, name)

    def test_the_plugin_comes_from_the_repository_it_was_added_from_and_nowhere_else(self):
        """A path inside the repository: no package index, archive or other repository is named."""
        [entry] = self.listed["plugins"]
        source = entry["source"]
        self.assertIsInstance(source, str)
        self.assertTrue(source.startswith("./"))
        self.assertNotIn("..", source)
        self.assertEqual((ROOT / source).resolve(), ROOT)
        self.assertTrue((ROOT / source / ".claude-plugin" / "plugin.json").is_file())

    def test_the_version_is_the_manifests_alone(self):
        """Claude Code hands a person a new copy of a plugin only when its version changes, and reads the version from
        plugin.json before the list's entry. The list gives none, so the two can never disagree."""
        [entry] = self.listed["plugins"]
        for holder in (self.listed, self.listed.get("metadata", {}), entry):
            self.assertNotIn("version", holder)
        self.assertEqual(PLUGIN["version"], parsica_chronicle.__version__)

    def test_the_tree_check_expects_it_and_no_other_file_beside_it(self):
        spec = importlib.util.spec_from_file_location("check_tree", ROOT / "tools" / "check_tree.py")
        check_tree = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(check_tree)
        self.assertTrue(check_tree.allowed(".claude-plugin/marketplace.json"))
        self.assertFalse(check_tree.allowed(".claude-plugin/settings.json"))


class CodexManifestTests(unittest.TestCase):
    """The Codex plugin: this same repository, with OpenAI's portable manifest at its root and a marketplace of its own
    (OpenAI's plugin documentation). It carries the setup skill and the code, and no hooks: Codex's hooks stay where
    chronicle codex connect writes them."""

    def setUp(self):
        self.manifest = json.loads((ROOT / "plugin.json").read_text(encoding="utf-8"))
        self.openai = self.manifest["extensions"]["com.openai"]
        self.marketplace = json.loads((ROOT / ".agents" / "plugins" / "marketplace.json").read_text(encoding="utf-8"))

    def test_it_is_the_claude_code_plugins_twin_by_name_version_and_license(self):
        self.assertEqual(self.manifest["$schema"], "https://agent-plugins.org/schemas/1.0.0/plugin.schema.json")
        self.assertEqual((self.manifest["name"], self.manifest["version"], self.manifest["license"]),
                         (PLUGIN["name"], PLUGIN["version"], PLUGIN["license"]))

    def test_it_names_no_hooks_so_codex_never_runs_claude_codes_from_it(self):
        """An explicit value takes the place of Codex's own search for hooks/hooks.json, which here is Claude
        Code's: run in Codex, its hooks would keep each turn under the wrong client."""
        self.assertEqual(self.openai["hooks"], [])
        self.assertTrue((ROOT / "hooks" / "hooks.json").is_file())

    def test_its_onboarding_skill_is_the_setup_skill_and_every_path_stays_inside_it(self):
        self.assertEqual(self.openai["onboardingSkill"], "./skills/setup/SKILL.md")

        def paths(value):
            if isinstance(value, str) and value.startswith("./"):
                yield value
            elif isinstance(value, dict):
                for item in value.values():
                    yield from paths(item)
            elif isinstance(value, list):
                for item in value:
                    yield from paths(item)

        found = list(paths(self.manifest)) + list(paths(self.marketplace))
        self.assertGreater(len(found), 1)
        for path in found:
            with self.subTest(path=path):
                reached = (ROOT / path).resolve()
                self.assertTrue(reached == ROOT or ROOT in reached.parents)
                self.assertTrue(reached.exists())

    def test_it_declares_no_tool_server_and_no_app(self):
        # Setup connects Chronicle's tool server in Codex's own settings (chronicle codex connect), by the program
        # folder's own Python, as it does Claude Code's.
        self.assertNotIn("apps", self.openai)
        self.assertNotIn("mcpServers", self.manifest)
        self.assertFalse((ROOT / "mcp.json").exists())

    def test_its_marketplace_lists_this_plugin_alone_at_the_repositorys_root(self):
        self.assertEqual(self.marketplace["name"], "parsica-chronicle")
        self.assertEqual(self.marketplace["interface"]["displayName"], self.openai["interface"]["displayName"])
        [entry] = self.marketplace["plugins"]
        self.assertEqual(entry["name"], self.manifest["name"])
        self.assertEqual(entry["source"], {"source": "local", "path": "./"})
        self.assertEqual(entry["policy"], {"installation": "AVAILABLE", "authentication": "ON_INSTALL"})
        self.assertEqual(entry["category"], self.openai["interface"]["category"])

    def test_its_interface_says_what_it_is_and_how_to_begin(self):
        interface = self.openai["interface"]
        self.assertEqual(interface["displayName"], "Parsica Chronicle")
        for key in ("shortDescription", "longDescription", "category"):
            with self.subTest(key=key):
                self.assertTrue(interface[key].strip())
        self.assertEqual(interface["defaultPrompt"], ["Set up Chronicle on this computer."])


class HooksTests(unittest.TestCase):
    def commands(self, event):
        return [hook for group in HOOKS["hooks"][event] for hook in group["hooks"]]

    def test_each_event_runs_the_launcher_with_its_route(self):
        routes = {"SessionStart": "start", "UserPromptSubmit": "turn", "Stop": "turn", "SessionEnd": "end"}
        self.assertEqual(set(HOOKS["hooks"]), set(routes))
        for event, route in routes.items():
            with self.subTest(event=event):
                [hook] = self.commands(event)
                self.assertEqual(hook["type"], "command")
                self.assertEqual(hook["command"], 'bash "${CLAUDE_PLUGIN_ROOT}/hooks/chronicle-hook.sh" ' + route)

    def test_the_hand_written_hooks_take_the_same_starts_as_the_plugin(self):
        document = (ROOT / "docs" / "connect.md").read_text(encoding="utf-8")
        self.assertEqual(re.findall(r'"matcher": "([^"]*)"', document), [HOOKS["hooks"]["SessionStart"][0]["matcher"]])

    def test_a_start_is_waited_for_and_a_turn_never_holds_a_session_up(self):
        # Every start Claude Code has: a new session, one resumed, after /clear, after a compaction, and a fork, as
        # Codex's hooks take theirs. Claude Code's hooks reference (code.claude.com/docs/en/hooks.md, under
        # "SessionStart") lists fork as a matcher of its own: "A new session forked from an existing one", from
        # --fork-session, /fork or /branch. Without it, a fork starts with no journal.
        self.assertEqual(HOOKS["hooks"]["SessionStart"][0]["matcher"], "startup|resume|clear|compact|fork")
        [start] = self.commands("SessionStart")
        self.assertNotIn("async", start)                                  # the journal has to arrive before work starts
        for event in ("UserPromptSubmit", "Stop"):
            [hook] = self.commands(event)
            self.assertIs(hook["async"], True)
        for event in HOOKS["hooks"]:
            for hook in self.commands(event):                   # a start, its own clock and 5 seconds (bridge.py)
                self.assertLessEqual(hook["timeout"], 30 if event == "SessionStart" else 15)

    def test_the_launcher_keeps_unix_line_endings_on_every_checkout(self):
        self.assertNotIn(b"\r", LAUNCHER.read_bytes())
        self.assertIn("*.sh text eol=lf", (ROOT / ".gitattributes").read_text(encoding="utf-8").splitlines())


# ---------------------------------------------------------------------- the launcher

@unittest.skipUnless(BASH, "bash is not on this computer")
class LauncherTests(unittest.TestCase):
    """The launcher in bash, as Claude Code runs it, against made-up program folders whose Python writes down how it
    was run."""

    def setUp(self):
        self.home = Path(tempfile.mkdtemp(prefix="chronicle-home-"))
        self.notes = self.home / "notes"

    def program(self, layout=("bin", "python"), store=None):
        python = (store or self.home / ".chronicle") / "program" / Path(*layout)
        python.parent.mkdir(parents=True)
        python.write_text("#!/bin/sh\n"
                          f'printf "%s\\n" "$@" > "{self.notes}.args"\n'
                          f'printf "%s" "$CHRONICLE_PLUGIN_VERSION" > "{self.notes}.version"\n'
                          f'cat > "{self.notes}.input"\n'
                          'echo "the program answered"\n', encoding="utf-8")
        python.chmod(0o755)
        return python

    def launch(self, route, payload=b'{"session_id": "s", "hook_event_name": "x"}', **env):
        done = subprocess.run([BASH, str(LAUNCHER), route], input=payload, capture_output=True, timeout=60,
                              env={"HOME": str(self.home), "PATH": os.environ.get("PATH", ""), **env})
        return done.returncode, done.stdout.decode("utf-8"), done.stderr.decode("utf-8")

    def ran(self):
        return (self.notes.with_suffix(".args").read_text(encoding="utf-8").split("\n")[:-1],
                self.notes.with_suffix(".version").read_text(encoding="utf-8"),
                self.notes.with_suffix(".input").read_bytes())

    def test_before_setup_a_session_start_says_so_in_one_line_and_nothing_else_runs(self):
        self.assertEqual(self.launch("start"), (0, NOTICE + "\n", ""))
        for route in ("turn", "end"):
            with self.subTest(route=route):
                self.assertEqual(self.launch(route), (0, "", ""))
        self.assertFalse(self.notes.with_suffix(".args").exists())

    def test_after_setup_each_hook_goes_to_the_programs_own_chronicle(self):
        self.program()
        for route in ("start", "turn", "end"):
            with self.subTest(route=route):
                code, out, _err = self.launch(route, payload=route.encode() + b" payload")
                self.assertEqual((code, out), (0, "the program answered\n"))
                args, version, given = self.ran()
                self.assertEqual(args, ["-m", "parsica_chronicle", "hook", route])
                self.assertEqual(version, PLUGIN["version"])              # so a start can say when they differ
                self.assertEqual(given, route.encode() + b" payload")     # the hook's JSON, passed on as it came

    def test_the_windows_layout_is_found(self):
        self.program(layout=("Scripts", "python.exe"))
        self.assertEqual(self.launch("turn")[:2], (0, "the program answered\n"))
        self.assertEqual(self.ran()[0], ["-m", "parsica_chronicle", "hook", "turn"])

    def test_a_store_folder_named_elsewhere_is_the_one_used(self):
        elsewhere = self.home / "elsewhere"
        self.program(store=elsewhere)
        self.assertEqual(self.launch("start")[1], NOTICE + "\n")          # not in the usual place
        self.assertEqual(self.launch("start", CHRONICLE_STORE_PATH=str(elsewhere))[1], "the program answered\n")

    def test_a_program_folder_without_its_python_is_not_set_up(self):
        (self.home / ".chronicle" / "program" / "bin").mkdir(parents=True)
        self.assertEqual(self.launch("start"), (0, NOTICE + "\n", ""))


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


@unittest.skipUnless(BASH, "bash is not on this computer")
class RealLauncherTests(unittest.TestCase):
    """The launcher against the real service on 127.0.0.1, set up in a temporary home folder. The program folder's
    Python is this test run's own, so that nothing is installed."""

    def setUp(self):
        self.home = Path(tempfile.mkdtemp(prefix="chronicle-home-"))
        self.store = self.home / ".chronicle"
        self.port = free_port()
        self.children = []
        real_spawn = local.spawn

        def spawn(store):
            child = real_spawn(store)
            self.children.append(child)
            return child

        patcher = mock.patch.object(local, "spawn", spawn)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(self.end_children)
        self.assertEqual(self.run_local("setup", "--no-login-start", "--port", str(self.port), "--backups", "manual")[0],
                         0)
        python = self.store / "program" / "bin" / "python"
        python.parent.mkdir(parents=True)
        python.write_text(f'#!/bin/sh\nexec "{sys.executable}" "$@"\n', encoding="utf-8")
        python.chmod(0o755)

    def run_local(self, *argv):
        env = bare_env(HOME=str(self.home), USERPROFILE=str(self.home), PATH=os.environ.get("PATH", ""),
                       PYTHONPATH=os.environ.get("PYTHONPATH", ""))
        with mock.patch.dict(os.environ, env, clear=True), redirect_stdout(io.StringIO()) as out, \
                mock.patch("sys.stderr", new_callable=io.StringIO), mock.patch("sys.stdin.isatty", return_value=False):
            code = main(["local", *argv])
        return code, out.getvalue()

    def end_children(self):
        token = local.read_token(self.store)
        local.ask(self.port, token, "/local/stop", post=True)            # a service any test left running, too
        for child in self.children:
            try:
                child.wait(15)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait(10)

    def launch(self, route, payload):
        source = str(ROOT / "src")
        done = subprocess.run([BASH, str(LAUNCHER), route], input=json.dumps(payload).encode(), capture_output=True,
                              timeout=60, env=bare_env(HOME=str(self.home), USERPROFILE=str(self.home),
                                                       PATH=os.environ.get("PATH", ""),
                                                       PYTHONPATH=os.pathsep.join(filter(None, [source, os.environ.get(
                                                           "PYTHONPATH", "")]))))
        return done.returncode, done.stdout.decode("utf-8")

    def test_a_session_start_gets_the_journal_and_a_turn_is_kept(self):
        session = "launcher-real-1"
        code, out = self.launch("start", {"session_id": session, "hook_event_name": "SessionStart",
                                          "source": "startup", "cwd": str(self.home)})
        self.assertEqual(code, 0)
        context = json.loads(out)["hookSpecificOutput"]["additionalContext"]
        self.assertIn("Chronicle session", context)
        self.assertNotIn("the Claude Code plugin is version", context)    # the plugin and the program agree
        code, out = self.launch("turn", {"session_id": session, "hook_event_name": "UserPromptSubmit",
                                         "prompt": "A prompt that came through the plugin", "cwd": str(self.home)})
        self.assertEqual((code, out), (0, ""))
        token = local.read_token(self.store)
        self.assertEqual(local.ask(self.port, token)[1]["stats"]["counts"]["turns"], 1)

    def test_after_remove_the_plugin_starts_nothing_until_setup_again(self):
        """The plugin stays installed after remove, and its hooks once started the service again. Now a session
        start is told in one line, and nothing is sent or started until setup is run again."""
        token = local.read_token(self.store)
        code, out = self.run_local("remove")
        self.assertEqual(code, 0, out)
        self.assertEqual(local.ask(self.port, token)[0], "down")
        start = {"session_id": "launcher-real-2", "hook_event_name": "SessionStart", "source": "startup",
                 "cwd": str(self.home)}
        code, out = self.launch("start", start)
        self.assertEqual(code, 0)
        self.assertIn("Parsica Chronicle was removed from this computer",
                      json.loads(out)["hookSpecificOutput"]["additionalContext"])
        code, out = self.launch("turn", {"session_id": "launcher-real-2", "hook_event_name": "UserPromptSubmit",
                                         "prompt": "A prompt after remove", "cwd": str(self.home)})
        self.assertEqual((code, out), (0, ""))
        self.assertFalse(local._wait(lambda: local.ask(self.port, token)[0] == "up", 5))    # nothing started it

        self.assertEqual(self.run_local("setup", "--no-login-start", "--port", str(self.port))[0], 0)
        code, out = self.launch("start", start)
        self.assertEqual(code, 0)
        self.assertIn("Chronicle session", json.loads(out)["hookSpecificOutput"]["additionalContext"])
        self.assertEqual(local.ask(self.port, token)[1]["stats"]["counts"]["turns"], 0)   # the prompt was not kept


# ---------------------------------------------------------------------- the setup tool's stand-ins

class Programs:
    """Stands in for every program the setup tool runs, answering as the real ones do, and writes each command down.
    The program folder it makes holds files only; none of them runs."""

    def __init__(self, home, platform="linux"):
        self.home = home
        self.platform = platform
        self.ran = []
        self.pythons = {}                   # a command, as a tuple -> what that Python says it is
        self.on_path = set()                # the Pythons, and any other program, which() finds by name
        self.in_folders = set()             # programs which_in() finds, each by its full path
        self.py_launcher = False            # Windows' py command
        self.program_version = (3, 13, 1)   # the Python a program folder made here says it is
        self.program_broken = False
        self.venv_answer = None             # (status, text) when making a program folder fails
        self.pip_answer = None              # (status, text) when pip fails
        self.new_version = parsica_chronicle.__version__
        self.installed = None               # the Chronicle installed in the program folder
        self.installs = []                  # what pip was asked to install
        self.setup_answer = (0, "Chronicle is set up on this computer.\n  Running              yes\n\nNext, connect a "
                                "tool to it. For Claude Code:\n  claude mcp add --scope user chronicle -- something\n")
        self.status_answer = (0, "  Running              yes")
        self.start_answer = (0, "Chronicle is running, at http://127.0.0.1:8765.")
        self.cloud_answers = {
            "status": (0, "  Address              https://chronicle-abcd.onrender.com\n  Answering            yes, "
                          "Chronicle 1.0.0, and it takes this computer's token"),
            "remove": (0, "Chronicle in the cloud is switched off on this computer until setup is run again."),
            "setup": (0, "This computer is connected to your Chronicle in the cloud.")}
        self.service_up = False
        self.claude = "/usr/local/bin/claude"
        self.claude_here = True
        self.entry = None                   # Claude Code's tool server named chronicle: scope, command, args
        self.add_answer = None
        self.codex_answers = {
            "connect": (0, "Codex is connected to Chronicle: every Codex session.\n  Tool server   chronicle, in "
                           "/home/x/.codex/config.toml\nWhen a Codex session next starts, Codex says the hooks need "
                           "review. Trust them, or Chronicle's hooks do not run (its tools still work).\n"),
            "status": (0, "Codex's settings: /home/x/.codex\n  Tool server   Chronicle"),
            "disconnect": (0, "Codex: config.toml: Chronicle's tool server was taken out. hooks.json: Chronicle's "
                              "hooks were taken out.\n")}
        self.claude_answers = {             # chronicle claude, Claude Code's hooks in its own settings
            "connect": (0, "Claude Code's hooks are connected to Chronicle: every Claude Code session.\n"
                           "  Hooks         the journal at each start, and a copy of each turn, in "
                           "/home/x/.claude/settings.json\n"),
            "status": (1, "Claude Code's settings: /home/x/.claude/settings.json\n  Hooks         none of Chronicle's\n"
                          "  Plugin        not installed\n"),
            "disconnect": (0, "Claude Code: settings.json: Chronicle's hooks were taken out.\n")}

    def program_python(self):
        return setup_tool.program_python(self.home / ".chronicle" / "program")

    @staticmethod
    def program_itself(words):
        """The program's own command, run for real, here: what it keeps in the store folder's settings is what the
        setup tool reads back, by the program's own rules."""
        said = io.StringIO()
        try:
            with redirect_stdout(said), redirect_stderr(said):
                code = main(words)
        except SystemExit as stop:
            code = stop.code if isinstance(stop.code, int) else 2
        return code or 0, said.getvalue()

    def which(self, name):
        if name == "claude":
            return self.claude if self.claude_here else None
        if name == "py":
            return "C:/Windows/py.exe" if self.py_launcher else None
        for path in sorted(self.on_path):
            if Path(path).name == name:
                return path
        return None

    def which_in(self, name, folder):
        path = str(Path(folder) / name)
        return path if path in self.in_folders else None

    def run(self, argv, timeout=60):
        argv = [str(word) for word in argv]
        self.ran.append(argv)
        if argv[-2:] == ["-c", setup_tool.PROBE]:
            command = tuple(argv[:-2])
            if Path(command[0]).parts[-3:-1] in (("program", "bin"), ("program", "Scripts")):
                if Path(command[0]).exists() and not self.program_broken:
                    return 0, json.dumps({"version": list(self.program_version), "final": True,
                                          "executable": "/usr/local/bin/python3.13"})
                return 127, "not found"
            if command in self.pythons:
                version, final, executable = self.pythons[command]
                return 0, json.dumps({"version": list(version), "final": final, "executable": executable})
            return 127, "not found"
        if argv[1:3] == ["-m", "venv"]:
            if self.venv_answer:
                return self.venv_answer
            program = Path(argv[-1])
            if "--clear" in argv and program.exists():
                shutil.rmtree(program)
            program.mkdir(parents=True, exist_ok=True)
            (program / "pyvenv.cfg").write_text("home = /usr/local/bin\n", encoding="utf-8")
            python = setup_tool.program_python(program)
            python.parent.mkdir(parents=True, exist_ok=True)
            python.write_text("", encoding="utf-8")
            self.program_broken = False
            return 0, ""
        if argv[1:4] == ["-m", "pip", "install"]:
            if self.pip_answer:
                return self.pip_answer
            self.installs.append(argv[-1])
            self.installed = self.new_version
            return 0, "Building wheel for parsica-chronicle\nSuccessfully installed parsica-chronicle-%s\n" % self.new_version
        if argv[1:] == ["-m", "parsica_chronicle", "--version"]:
            return (0, "chronicle %s\n" % self.installed) if self.installed else (1, "No module named parsica_chronicle")
        if argv[1:4] == ["-m", "parsica_chronicle", "clients"]:
            return self.program_itself(argv[3:])
        if argv[1:4] == ["-m", "parsica_chronicle", "codex"]:
            return self.codex_answers[argv[4]]
        if argv[1:4] == ["-m", "parsica_chronicle", "claude"]:
            return self.claude_answers[argv[4]]
        if argv[1:4] == ["-m", "parsica_chronicle", "cloud"]:
            return self.cloud_answers[argv[4]]
        if argv[1:4] == ["-m", "parsica_chronicle", "local"]:
            action = argv[4]
            if action == "setup":
                self.service_up = self.setup_answer[0] == 0
                return self.setup_answer
            if action == "stop":
                was, self.service_up = self.service_up, False
                return 0, ("Chronicle has stopped. It starts again with: chronicle local start." if was
                           else "Chronicle was not running.")
            if action == "start":
                self.service_up = self.service_up or self.start_answer[0] == 0
                return self.start_answer
            if action == "status":
                return self.status_answer
            if action == "remove":
                self.service_up = False
                return 0, "There was no login entry to remove.\nThe service was stopped.\nYour store was not touched."
        if argv[0] == self.claude:
            words = argv[1:]
            if words[:3] == ["mcp", "get", "chronicle"]:
                if self.entry is None:
                    return 1, 'No MCP server named "chronicle".'
                self.service_up = True                    # Claude Code starts the server to try it; the bridge, the service
                scope, command, args = self.entry
                return 0, ("chronicle:\n  Scope: %s\n  Status: √ Connected\n  Type: stdio\n  Command: %s\n  Args: %s\n"
                           "  Environment:\n" % (scope, command, args))
            if words[:2] == ["mcp", "add"]:
                if self.add_answer:
                    return self.add_answer
                command = words[words.index("--") + 1:]
                self.entry = ("User config (available in all your projects)", command[0], " ".join(command[1:]))
                return 0, "Added stdio MCP server chronicle"
            if words[:3] == ["mcp", "remove", "chronicle"]:
                self.entry = None
                return 0, "Removed MCP server chronicle"
        raise AssertionError("an unexpected command: %r" % (argv,))


class SetupCase(unittest.TestCase):
    platform = "linux"

    def setUp(self):
        self.home = Path(tempfile.mkdtemp(prefix="chronicle-home-"))
        self.store = self.home / ".chronicle"
        self.programs = Programs(self.home, self.platform)
        self.running = ((3, 13, 1), True, "/usr/local/bin/python3.13")
        self.files = set()                                  # what exists() says is there, for finding Pythons
        for name, value in (("run", self.programs.run), ("which", self.programs.which),
                            ("which_in", self.programs.which_in),
                            ("exists", lambda path: str(path) in self.files),
                            ("running_python", lambda: self.running), ("PLATFORM", self.platform)):
            patcher = mock.patch.object(setup_tool, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        patcher = mock.patch.dict(os.environ, {"HOME": str(self.home), "USERPROFILE": str(self.home)})
        patcher.start()
        self.addCleanup(patcher.stop)
        os.environ.pop("CHRONICLE_STORE_PATH", None)
        os.environ.pop("CODEX_HOME", None)                  # a Codex of this computer's own would be found by it
        os.environ.pop("CLAUDE_CONFIG_DIR", None)           # and so would a Claude Code's
        os.environ.pop("FLYCTL_INSTALL", None)              # and Fly.io's installer may have set where fly lives

    def tool(self, *argv):
        with redirect_stdout(io.StringIO()) as out:
            code = setup_tool.main(list(argv))
        return code, out.getvalue()

    def python(self):
        return str(setup_tool.program_python(self.store / "program"))

    def commands(self, kind):
        """The commands of one kind that ran, without their program: venv, pip, local, codex, cloud, clients, claude
        (the claude command), hooks (chronicle claude)."""
        found = []
        for argv in self.programs.ran:
            if kind == "claude" and argv[0] == self.programs.claude:
                found.append(argv[1:])
            elif kind in ("local", "codex", "cloud", "clients") and argv[1:4] == ["-m", "parsica_chronicle", kind]:
                found.append(argv[4:])
            elif kind == "hooks" and argv[1:4] == ["-m", "parsica_chronicle", "claude"]:
                found.append(argv[4:])
            elif kind == "venv" and argv[1:3] == ["-m", "venv"]:
                found.append([argv[0]] + argv[3:])
            elif kind == "pip" and argv[1:4] == ["-m", "pip", "install"]:
                found.append(argv[4:])
        return found


# ---------------------------------------------------------------------- the setup tool: what it runs on, and finding Python

class SourceTests(unittest.TestCase):
    def test_it_is_written_for_python_3_8_and_newer(self):
        text = TOOL.read_text(encoding="utf-8")
        ast.parse(text, feature_version=(3, 8))
        for newer in ("removeprefix", "removesuffix", "is_relative_to", "functools.cache", "zoneinfo", "tomllib",
                      "match ", "str | ", " | None"):
            self.assertNotIn(newer, text)

    def test_it_never_touches_the_token(self):
        text = TOOL.read_text(encoding="utf-8")
        self.assertNotIn(local.TOKEN_FILE, text)
        self.assertNotIn(local.TOKEN_NAME, text)

    def test_it_agrees_with_local_mode(self):
        self.assertEqual(setup_tool.FOLDER, local.FOLDER)
        self.assertEqual(setup_tool.TOKEN_STORES, local.TOKEN_STORES)
        self.assertEqual(setup_tool.BACKUPS, backup.POLICIES)
        project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
        self.assertEqual(project["requires-python"], ">=%d.%d" % setup_tool.NEEDED)
        self.assertEqual(setup_tool.SOURCE, ROOT)
        self.assertEqual(setup_tool.source_version(), parsica_chronicle.__version__)
        for env in ({}, {"CHRONICLE_STORE_PATH": "/somewhere/else"}):
            self.assertEqual(setup_tool.default_store(env), local.default_store(env))
        # Where chronicle local setup's own advice on connecting a tool begins, which the tool leaves out.
        self.assertIn('print("' + setup_tool.NEXT_STEPS.replace("\n", "\\n"),
                      (ROOT / "src" / "parsica_chronicle" / "local.py").read_text(encoding="utf-8"))

    def test_the_bridge_it_connects_is_the_one_local_mode_gives(self):
        home = Path.home()
        for store in (home / ".chronicle", home / "elsewhere"):
            with self.subTest(store=store):
                given = setup_tool.bridge_argv(Path("/p/program"), store)
                expected = local.bridge_command(store)                    # quoted as this computer quotes it
                self.assertEqual(joined([sys.executable, *given[1:]]), expected)   # the same, by another Python


class FindPythonTests(SetupCase):
    def test_the_python_running_setup_is_used_when_it_is_new_enough(self):
        python, too_old = setup_tool.find_python()
        self.assertEqual((python.executable, python.version, too_old), ("/usr/local/bin/python3.13", (3, 13, 1), []))
        self.assertEqual(self.programs.ran, [])                           # nothing else was asked

    def test_otherwise_the_newest_final_one_found_is_used(self):
        self.running = ((3, 9, 6), True, "/usr/bin/python3")
        # On the PATH: a 3.12, and a 3.15 that is not a final release. Found only by its place: a 3.14, newer than
        # the 3.12 and looked at after it.
        self.programs.pythons = {("/usr/local/bin/python3.12",): ((3, 12, 8), True, "/usr/local/bin/python3.12"),
                                 ("/usr/local/bin/python3.15",): ((3, 15, 0), False, "/usr/local/bin/python3.15"),
                                 ("/usr/local/bin/python3",): ((3, 12, 8), True, "/usr/local/bin/python3.12"),
                                 ("/usr/bin/python3.14",): ((3, 14, 2), True, "/usr/bin/python3.14")}
        self.programs.on_path = {"/usr/local/bin/python3.12", "/usr/local/bin/python3.15", "/usr/local/bin/python3"}
        self.files = {"/usr/bin/python3.14"}
        python, too_old = setup_tool.find_python()
        self.assertEqual((python.executable, python.version), ("/usr/bin/python3.14", (3, 14, 2)))
        self.assertEqual(too_old, [((3, 9, 6), "/usr/bin/python3"), ((3, 15, 0), "/usr/local/bin/python3.15")])
        probed = [argv[0] for argv in self.programs.ran]
        self.assertLess(probed.index("/usr/local/bin/python3.12"), probed.index("/usr/bin/python3.14"))

    def test_the_places_each_system_keeps_a_python_are_looked_in(self):
        self.running = ((3, 9, 6), True, "/usr/bin/python3")
        cases = {
            "darwin": ["/opt/homebrew/bin/python3.13", "/usr/local/bin/python3.12",
                       "/Library/Frameworks/Python.framework/Versions/3.14/bin/python3"],
            "linux": ["/usr/local/bin/python3.13", "/usr/bin/python3.12"],
            "win32": [str(Path("C:/Users/me/AppData/Local") / "Programs" / "Python" / "Python313" / "python.exe")],
        }
        for platform, paths in cases.items():
            with self.subTest(platform=platform), mock.patch.object(setup_tool, "PLATFORM", platform):
                self.files = set(paths)
                found = setup_tool.candidates({"LOCALAPPDATA": "C:/Users/me/AppData/Local"})
                self.assertEqual(sorted(command[0] for command in found), sorted(paths))

    def test_on_windows_the_py_launcher_is_asked_for_each_version(self):
        self.running = ((3, 9, 6), True, "C:/Python39/python.exe")
        self.programs.pythons = {("py", "-3.13"): ((3, 13, 1), True, "C:/Python313/python.exe")}
        self.programs.py_launcher = True
        with mock.patch.object(setup_tool, "PLATFORM", "win32"):
            python, _too_old = setup_tool.find_python(env={})
        self.assertEqual(python.executable, "C:/Python313/python.exe")
        asked = [argv[:2] for argv in self.programs.ran if argv[0] == "py"]
        self.assertEqual(asked, [["py", "-3.%d" % minor] for minor in setup_tool.MINORS])

    def test_apples_own_python_is_never_run_on_a_mac(self):
        self.running = ((3, 9, 6), True, "/usr/bin/python3")
        self.programs.pythons = {("/usr/bin/python3",): ((3, 9, 6), True, "/usr/bin/python3")}
        self.programs.on_path = {"/usr/bin/python3"}
        with mock.patch.object(setup_tool, "PLATFORM", "darwin"):
            python, _too_old = setup_tool.find_python()
        self.assertIsNone(python)
        self.assertEqual([argv for argv in self.programs.ran if argv[0] == "/usr/bin/python3"], [])

    def test_a_python_named_on_the_command_line_is_the_only_one_asked(self):
        self.programs.pythons = {("/opt/py/bin/python3",): ((3, 12, 4), True, "/opt/py/bin/python3.12")}
        python, _too_old = setup_tool.find_python("/opt/py/bin/python3")
        self.assertEqual(python.executable, "/opt/py/bin/python3.12")
        self.programs.pythons = {("/opt/old/python3",): ((3, 11, 9), True, "/opt/old/python3")}
        with self.assertRaises(setup_tool.SetupError) as refused:
            setup_tool.find_python("/opt/old/python3")
        self.assertIn("/opt/old/python3 is not a Python 3.12 or newer", str(refused.exception))

    def test_with_no_python_new_enough_it_says_what_to_install_and_changes_nothing(self):
        self.running = ((3, 9, 6), True, "/usr/bin/python3")
        for platform, says in (("darwin", "brew install python@3.13"), ("win32", "winget install Python.Python.3.13"),
                               ("linux", "python3.13-venv")):
            with self.subTest(platform=platform), mock.patch.object(setup_tool, "PLATFORM", platform):
                code, out = self.tool("install")
                self.assertEqual(code, 1)
                self.assertIn("Setup stopped: no Python 3.12 or newer was found on this computer. Chronicle needs one.",
                              out)
                self.assertIn("  Found Python 3.9.6 at /usr/bin/python3, which is too old.", out)
                self.assertIn(says, out)
                self.assertIn("Then run setup again. Nothing was changed.", out)
                self.assertFalse(self.store.exists())


# ---------------------------------------------------------------------- the setup tool: install

class InstallTests(SetupCase):
    def test_a_first_install_makes_the_program_folder_installs_sets_up_and_connects(self):
        code, out = self.tool("install", "--token-store", "file", "--backups", "rolling")
        self.assertEqual(code, 0, out)
        program = self.store / "program"
        self.assertEqual(self.commands("venv"), [["/usr/local/bin/python3.13", str(program)]])
        self.assertEqual(self.commands("pip"), [["--disable-pip-version-check", "--no-input", "--upgrade", str(ROOT)]])
        self.assertEqual(self.commands("local"), [["setup", "--store", str(self.store), "--token-store", "file",
                                                   "--backups", "rolling"]])
        self.assertEqual(self.commands("claude"), [["mcp", "get", "chronicle"],
                                                   ["mcp", "add", "--scope", "user", "chronicle", "--", self.python(),
                                                    "-m", "parsica_chronicle", "mcp"]])
        if os.name == "nt":                                               # made as Python makes a folder private
            self.assertTrue(like_a_private_folder(self.store))
        else:
            self.assertEqual(self.store.stat().st_mode & 0o777, 0o700)    # made private, as local mode keeps it
        self.assertIn("Python:       3.13.1, /usr/local/bin/python3.13\n", out)
        self.assertIn("Program:      Chronicle %s, in %s\n" % (parsica_chronicle.__version__, program), out)
        self.assertIn("Chronicle is set up on this computer.\n  Running              yes\n", out)
        self.assertNotIn("Next, connect a tool", out)                     # this tool did the connecting itself
        self.assertIn("Claude Code:  connected, for every project (claude mcp add, user scope)\n", out)
        self.assertIn("- Start a new Claude Code session.", out)
        chronicle = program / "bin" / "chronicle"                     # each line quoted as the tool quotes it
        self.assertIn("- The journal in a browser:  %s\n" % setup_tool.join([chronicle, "local", "open"]), out)
        self.assertIn("run %s, then %s and %s." % (setup_tool.join([chronicle, "copies", "off", "--store", self.store]),
                                                   setup_tool.join([chronicle, "local", "stop"]),
                                                   setup_tool.join([chronicle, "local", "start"])), out)
        self.assertIn("pip install --disable-pip-version-check", (self.store / setup_tool.LOG).read_text(encoding="utf-8"))

    def test_choices_left_out_are_left_to_local_setup(self):
        self.tool("install")
        self.assertEqual(self.commands("local"), [["setup", "--store", str(self.store)]])
        self.tool("install", "--port", "25001", "--no-login-start", "--backups", "manual")
        self.assertEqual(self.commands("local")[-1], ["setup", "--store", str(self.store), "--backups", "manual",
                                                      "--port", "25001", "--no-login-start"])

    def test_the_keychain_brings_its_extra(self):
        self.tool("install", "--token-store", "keychain")
        self.assertEqual(self.programs.installs, [str(ROOT) + "[keychain]"])
        (self.store / "settings.json").write_text(json.dumps({"local": {"token": "keychain"}}), encoding="utf-8")
        self.tool("install")                                               # chosen before, and not named again
        self.assertEqual(self.programs.installs[-1], str(ROOT) + "[keychain]")
        self.tool("install", "--token-store", "file")
        self.assertEqual(self.programs.installs[-1], str(ROOT))

    def test_running_it_again_updates_the_program_and_keeps_everything(self):
        self.tool("install")
        self.programs.ran.clear()
        code, out = self.tool("install")
        self.assertEqual(code, 0, out)
        self.assertEqual(self.commands("venv"), [])                       # the program folder is kept
        self.assertEqual(self.commands("local"), [["stop", "--store", str(self.store)],
                                                  ["setup", "--store", str(self.store)]])     # back on the new code
        self.assertEqual(len(self.commands("pip")), 1)
        self.assertEqual(self.commands("claude"), [["mcp", "get", "chronicle"]])
        self.assertIn("(already this version; installed again)", out)
        self.assertIn("Claude Code:  already connected, for every project\n", out)

    def test_an_update_says_which_version_it_was(self):
        self.tool("install")
        self.programs.new_version = "9.9.9"
        _code, out = self.tool("install")
        self.assertIn("Program:      Chronicle 9.9.9 (it was %s), in" % parsica_chronicle.__version__, out)
        self.assertIn("Note:         this copy of the code says it is %s, and 9.9.9 was installed."
                      % parsica_chronicle.__version__, out)

    def test_a_program_folder_whose_python_has_gone_is_made_again(self):
        self.tool("install")
        self.programs.program_broken = True
        self.programs.ran.clear()
        code, out = self.tool("install")
        self.assertEqual(code, 0, out)
        self.assertEqual(self.commands("venv"), [["/usr/local/bin/python3.13", "--clear", str(self.store / "program")]])
        self.assertNotIn(["stop", "--store", str(self.store)], self.commands("local"))    # nothing to stop it with

    def test_a_python_named_on_the_command_line_makes_the_folder_again(self):
        self.tool("install")
        self.programs.pythons = {("/opt/py/python3.12",): ((3, 12, 4), True, "/opt/py/python3.12")}
        self.programs.ran.clear()
        self.tool("install", "--python", "/opt/py/python3.12")
        self.assertEqual(self.commands("venv"), [["/opt/py/python3.12", "--clear", str(self.store / "program")]])

    def test_an_empty_program_folder_is_used_and_anything_else_there_is_left_alone(self):
        (self.store / "program").mkdir(parents=True)
        self.assertEqual(self.tool("install")[0], 0)
        self.assertEqual(self.commands("venv")[0], ["/usr/local/bin/python3.13", str(self.store / "program")])
        other = self.home / "other-store"
        (other / "program").mkdir(parents=True)
        (other / "program" / "notes.txt").write_text("someone's own file", encoding="utf-8")
        self.programs.ran.clear()
        code, out = self.tool("install", "--store", str(other))
        self.assertEqual(code, 1)
        self.assertIn("Setup stopped: %s is there, and it is not Chronicle's program folder." % (other / "program"), out)
        self.assertEqual((self.commands("venv"), self.commands("pip")), ([], []))
        self.assertTrue((other / "program" / "notes.txt").exists())

    def test_ubuntu_and_debian_are_told_which_package_makes_a_program_folder(self):
        self.programs.venv_answer = (1, "The virtual environment was not created successfully because ensurepip is "
                                        "not available.  On Debian/Ubuntu systems, you need to install the "
                                        "python3-venv package")
        code, out = self.tool("install")
        self.assertEqual(code, 1)
        self.assertIn("sudo apt install python3.13-venv", out)
        self.assertEqual(self.commands("pip"), [])

    def test_a_program_folder_that_cannot_be_made_says_why(self):
        self.programs.venv_answer = (1, "Error: [Errno 13] Permission denied: '/somewhere'")
        code, out = self.tool("install")
        self.assertEqual(code, 1)
        self.assertIn("the program folder could not be made with /usr/local/bin/python3.13:\n"
                      "Error: [Errno 13] Permission denied: '/somewhere'", out)

    def test_an_install_that_fails_says_what_pip_said_and_where_the_rest_is(self):
        self.programs.pip_answer = (1, "Looking in indexes\nERROR: Could not find a version that satisfies the "
                                       "requirement hatchling>=1.25\n")
        code, out = self.tool("install")
        self.assertEqual(code, 1)
        self.assertIn("ERROR: Could not find a version that satisfies the requirement hatchling>=1.25", out)
        self.assertIn("All of it is in %s." % (self.store / setup_tool.LOG), out)
        self.assertIn("needs the network", out)
        self.assertIn("hatchling>=1.25", (self.store / setup_tool.LOG).read_text(encoding="utf-8"))
        self.assertEqual(self.commands("local"), [])                      # nothing was set up on a failed install

    def test_a_local_setup_that_stops_says_why_and_one_that_did_not_start_says_where_its_log_is(self):
        self.programs.setup_answer = (2, "chronicle: port 24766 on this computer is in use by something else. Pick "
                                         "another with: chronicle local setup --port NUMBER")
        code, out = self.tool("install")
        self.assertEqual(code, 1)
        self.assertIn("Setup stopped: chronicle local setup stopped:\nchronicle: port 24766", out)
        self.assertEqual(self.commands("claude"), [])
        self.programs.setup_answer = (1, "Chronicle is set up on this computer, but the service did not answer yet.")
        code, out = self.tool("install")
        self.assertEqual(code, 1)
        self.assertIn("- The service did not answer yet. Its log is %s." % (self.store / "local.log"), out)

    def test_without_the_claude_command_it_gives_the_line_to_run(self):
        self.programs.claude_here = False
        code, out = self.tool("install")
        self.assertEqual(code, 1)
        self.assertIn("Claude Code:  not connected yet: the claude command is not on this computer's PATH. Run this "
                      "where it is:\n  claude mcp add --scope user chronicle -- %s\n"
                      % setup_tool.join([self.python(), "-m", "parsica_chronicle", "mcp"]), out)
        self.assertNotIn("- Start a new Claude Code session.", out)

    def test_an_older_chronicle_connection_is_replaced(self):
        for command, args in (("/old/program/bin/python", "-m parsica_chronicle mcp"),
                              ("/home/me/.local/bin/chronicle", "mcp")):
            with self.subTest(command=command):
                self.programs.entry = ("User config (available in all your projects)", command, args)
                self.programs.ran.clear()
                code, out = self.tool("install")
                self.assertEqual(code, 0, out)
                self.assertEqual(self.commands("claude"), [["mcp", "get", "chronicle"],
                                                           ["mcp", "remove", "chronicle", "-s", "user"],
                                                           ["mcp", "add", "--scope", "user", "chronicle", "--",
                                                            self.python(), "-m", "parsica_chronicle", "mcp"]])

    def test_another_tool_server_named_chronicle_is_left_alone(self):
        self.programs.entry = ("User config (available in all your projects)", "npx", "-y some-other-chronicle")
        code, out = self.tool("install")
        self.assertEqual(code, 1)
        self.assertEqual(self.commands("claude"), [["mcp", "get", "chronicle"]])
        self.assertIn("Claude Code already has a tool server named chronicle, and it is not Chronicle, so it was "
                      "left alone.", out)

    def test_an_add_that_fails_says_so_and_gives_the_line_to_run(self):
        self.programs.add_answer = (1, "Error: something went wrong")
        code, out = self.tool("install")
        self.assertEqual(code, 1)
        self.assertIn("not connected: claude mcp add said:\nError: something went wrong\nTo connect it by hand:", out)

    def test_no_claude_leaves_claude_code_alone(self):
        code, out = self.tool("install", "--no-claude")
        self.assertEqual(code, 0, out)
        self.assertEqual(self.commands("claude"), [])
        self.assertIn("Claude Code:  left out: --no-claude\n", out)

    def test_a_store_folder_named_elsewhere_is_named_to_everything(self):
        elsewhere = self.home / "elsewhere"
        code, out = self.tool("install", "--store", str(elsewhere))
        self.assertEqual(code, 0, out)
        program = elsewhere / "program"
        self.assertEqual(self.commands("local"), [["setup", "--store", str(elsewhere)]])
        self.assertEqual(self.commands("claude")[-1][-5:], ["-m", "parsica_chronicle", "mcp", "--store", str(elsewhere)])
        self.assertIn(setup_tool.join([program / "bin" / "chronicle", "local", "open", "--store", elsewhere]), out)


class CodexSetupTests(SetupCase):
    def test_codex_too_connects_every_codex_session_after_claude_code(self):
        code, out = self.tool("install", "--codex")
        self.assertEqual(code, 0, out)
        self.assertEqual(self.commands("codex"), [["connect", "--store", str(self.store)]])
        self.assertLess(max(i for i, argv in enumerate(self.programs.ran) if argv[0] == self.programs.claude),
                        next(i for i, argv in enumerate(self.programs.ran) if "codex" in argv[1:4]))
        self.assertIn("Codex:        Codex is connected to Chronicle: every Codex session.\n", out)
        self.assertIn("  When a Codex session next starts, Codex says the hooks need review.", out)
        self.assertIn("The codex command is not on this computer's PATH yet", out)

    def test_codex_alone_and_one_project(self):
        project = str(self.home / "storefront")
        os.mkdir(project)                                                # a project's folder, there as it would be
        code, out = self.tool("install", "--no-claude", "--codex-project", project)
        self.assertEqual(code, 0, out)
        self.assertEqual(self.commands("claude"), [])
        self.assertEqual(self.commands("codex"), [["connect", "--store", str(self.store), "--project", project]])

    def test_a_codex_connect_that_stops_is_said_and_the_install_does_not_end_well(self):
        self.programs.codex_answers["connect"] = (2, "chronicle: /home/x/.codex/config.toml already has a tool "
                                                     "server named chronicle, and it is not Chronicle, so nothing "
                                                     "was changed. To connect Chronicle in its place, remove that "
                                                     "one first")
        code, out = self.tool("install", "--codex")
        self.assertEqual(code, 1)
        self.assertIn("Codex:        not connected: chronicle: /home/x/.codex/config.toml already has a tool server", out)

    def test_without_codex_nothing_of_it_runs(self):
        self.tool("install")
        self.tool("status")
        self.tool("remove")
        self.assertEqual(self.commands("codex"), [])                     # no Codex settings folder on this computer

    def test_status_and_remove_take_codex_in_where_its_settings_are(self):
        self.tool("install", "--codex")
        (self.home / ".codex").mkdir()
        _code, out = self.tool("status")
        self.assertIn("Codex:        connected, for every Codex session\n", out)
        self.programs.codex_answers["status"] = (1, "  Tool server   not connected")
        _code, out = self.tool("status")
        self.assertIn("Codex:        not connected for every Codex session. To connect it, run install again with "
                      "--codex.\n", out)
        self.programs.ran.clear()
        code, out = self.tool("remove")
        self.assertEqual(code, 0)
        self.assertEqual(self.commands("codex"), [["disconnect"]])
        self.assertIn("Codex:        config.toml: Chronicle's tool server was taken out.", out)
        self.assertLess(next(i for i, argv in enumerate(self.programs.ran) if "codex" in argv[1:4]),
                        next(i for i, argv in enumerate(self.programs.ran) if argv[3:5] == ["local", "remove"]))

    def test_remove_takes_a_projects_codex_connection_out_when_named(self):
        project = str(self.home / "storefront")
        os.mkdir(project)
        self.tool("install", "--codex-project", project)
        self.programs.ran.clear()
        self.tool("remove", "--codex-project", project)
        self.assertEqual(self.commands("codex"), [["disconnect", "--project", project]])


class ClaudeHooksSetupTests(SetupCase):
    """Set up from Codex: Claude Code's hooks in its own settings too (chronicle claude connect), which leaves them out
    while the Claude Code plugin is installed and on, and says so."""

    def written(self, form="line"):
        """Claude Code's settings as chronicle claude connect leaves them: its hooks as one command line, or as a
        program and its words, as on Windows."""
        hook = {"type": "command", "command": "/p/bin/python -m parsica_chronicle hook start"}
        if form == "words":
            hook = {"type": "command", "command": "C:/p/python.exe",
                    "args": ["-m", "parsica_chronicle", "hook", "start"]}
        (self.home / ".claude").mkdir(exist_ok=True)
        (self.home / ".claude" / "settings.json").write_text(
            json.dumps({"hooks": {"SessionStart": [{"hooks": [hook]}]}}), encoding="utf-8")

    def test_from_codex_claude_codes_tools_then_its_hooks_then_codex(self):
        code, out = self.tool("install", "--codex", "--claude-hooks")
        self.assertEqual(code, 0, out)
        self.assertEqual(self.commands("hooks"), [["connect", "--store", str(self.store)]])
        ran = self.programs.ran
        hooks_at = next(i for i, argv in enumerate(ran) if argv[1:4] == ["-m", "parsica_chronicle", "claude"])
        self.assertLess(max(i for i, argv in enumerate(ran) if argv[0] == self.programs.claude), hooks_at)
        self.assertLess(hooks_at, next(i for i, argv in enumerate(ran) if "codex" in argv[1:4]))
        self.assertIn("Claude hooks: Claude Code's hooks are connected to Chronicle: every Claude Code session.\n", out)
        self.assertIn("\n  Hooks         the journal at each start, and a copy of each turn", out)

    def test_without_the_flag_or_hooks_written_before_nothing_of_it_runs(self):
        self.tool("install")
        self.tool("install", "--codex")
        self.assertEqual(self.commands("hooks"), [])                     # the plugin brings them, as before

    def test_once_written_every_install_keeps_them_up_to_date_in_either_form(self):
        for form in ("line", "words"):
            with self.subTest(form=form):
                self.written(form)
                self.programs.ran.clear()
                code, out = self.tool("install")
                self.assertEqual(code, 0, out)
                self.assertEqual(self.commands("hooks"), [["connect", "--store", str(self.store)]])

    def test_with_the_plugin_on_connect_writes_none_and_says_so(self):
        self.programs.claude_answers["connect"] = (0, "Claude Code's sessions get Chronicle's hooks from its plugin.\n"
                                                      "The Claude Code plugin is installed and switched on "
                                                      "(parsica-chronicle@parsica), and brings Chronicle's hooks to "
                                                      "every session, so none were written in settings.json.\n")
        code, out = self.tool("install", "--codex", "--claude-hooks")
        self.assertEqual(code, 0, out)
        self.assertIn("Claude hooks: Claude Code's sessions get Chronicle's hooks from its plugin.\n", out)
        self.assertIn("\n  The Claude Code plugin is installed and switched on", out)

    def test_claude_code_not_on_this_computer_is_left_out_and_said(self):
        self.programs.claude_here = False
        _code, out = self.tool("install", "--codex", "--claude-hooks")
        self.assertEqual(self.commands("hooks"), [])
        self.assertIn("Claude hooks: left out: Claude Code is not on this computer\n", out)

    def test_a_connect_that_stops_is_said_and_the_install_does_not_end_well(self):
        self.programs.claude_answers["connect"] = (2, "chronicle: /home/x/.claude/settings.json is not JSON that can "
                                                      "be read (Expecting value), so nothing was changed")
        code, out = self.tool("install", "--claude-hooks")
        self.assertEqual(code, 1)
        self.assertIn("Claude hooks: not written: chronicle: /home/x/.claude/settings.json is not JSON", out)

    def test_no_claude_and_claude_hooks_are_never_both_given(self):
        with self.assertRaises(SystemExit), mock.patch("sys.stderr", new_callable=io.StringIO):
            setup_tool.main(["install", "--no-claude", "--claude-hooks"])

    def test_status_says_where_every_sessions_hooks_come_from(self):
        self.tool("install")
        for answer, said in (((0, "  Hooks         none of Chronicle's\n  Plugin        installed and switched on "
                                  "(parsica-chronicle@parsica)\n"), "from the Claude Code plugin, in every session"),
                             ((0, "  Hooks         SessionStart, UserPromptSubmit, Stop, SessionEnd\n  Plugin        "
                                  "not installed\n"), "in Claude Code's own settings, for every session"),
                             ((1, "  Hooks         none of Chronicle's\n  Plugin        not installed\n"),
                              "none for every session: the Claude Code plugin brings them where it runs. Without the "
                              "plugin, run install again with --claude-hooks.")):
            with self.subTest(said=said):
                self.programs.claude_answers["status"] = answer
                _code, out = self.tool("status")
                self.assertIn("Claude hooks: " + said + "\n", out)

    def test_remove_takes_out_hooks_it_wrote_and_nothing_where_it_wrote_none(self):
        self.tool("install")
        self.programs.ran.clear()
        self.tool("remove")
        self.assertEqual(self.commands("hooks"), [])
        self.tool("install")
        self.written()
        self.programs.ran.clear()
        code, out = self.tool("remove")
        self.assertEqual(code, 0)
        self.assertEqual(self.commands("hooks"), [["disconnect"]])
        self.assertIn("Claude hooks: settings.json: Chronicle's hooks were taken out.\n", out)
        self.assertIn("The plugin itself is removed with claude plugin uninstall parsica-chronicle@parsica-chronicle, "
                      "in a terminal, or in Codex with /plugins\n", out)


class KeptAnswersTests(SetupCase):
    """The answers about Claude Code and Codex are kept in the store folder's settings by the program's own command
    (chronicle clients), and the install line with none of them keeps them: an update from Codex, a setup again after a
    remove, and one project's Codex sessions."""

    LEFT_OUT = ("Claude Code:  left out, as answered at an earlier install (--no-claude). To connect it, run install "
                "again with --claude-hooks.\n")

    def setUp(self):
        super().setUp()
        self.project = self.home / "storefront"
        self.project.mkdir()

    def kept(self):
        saved = json.loads((self.store / "settings.json").read_text(encoding="utf-8"))["local"]
        return {name: value for name, value in saved.items() if name in ("claude", "codex")}

    def test_the_answers_given_are_kept_by_the_programs_own_command_and_none_given_writes_nothing(self):
        code, out = self.tool("install", "--no-claude", "--codex-project", str(self.project))
        self.assertEqual(code, 0, out)
        self.assertEqual(self.commands("clients"), [["--store", str(self.store), "--claude", "no", "--codex",
                                                     str(self.project)]])
        self.assertEqual(self.kept(), {"claude": "no", "codex": str(self.project)})
        self.programs.ran.clear()
        self.assertEqual(self.tool("install")[0], 0)
        self.assertEqual(self.commands("clients"), [])
        self.assertEqual(self.kept(), {"claude": "no", "codex": str(self.project)})

    def test_an_update_from_codex_keeps_a_no_to_claude_code(self):
        self.tool("install", "--codex", "--no-claude")
        for line in (["install"], ["install", "--codex"]):               # the update line, and the one given before
            with self.subTest(line=line):
                self.programs.ran.clear()
                code, out = self.tool(*line)
                self.assertEqual(code, 0, out)
                self.assertEqual(self.commands("claude"), [])           # Claude Code is not asked anything
                self.assertEqual(self.commands("hooks"), [])
                self.assertEqual(self.commands("codex"), [["connect", "--store", str(self.store)]])
                self.assertIn(self.LEFT_OUT, out)
        self.programs.claude_here = False                               # and without the claude command
        code, out = self.tool("install")
        self.assertEqual(code, 0, out)
        self.assertNotIn("claude mcp add", out)

    def test_an_update_from_codex_keeps_a_yes_to_claude_code_and_its_hooks(self):
        self.tool("install", "--codex", "--claude-hooks")
        self.programs.ran.clear()
        code, out = self.tool("install")
        self.assertEqual(code, 0, out)
        self.assertEqual(self.commands("claude"), [["mcp", "get", "chronicle"]])         # connected already
        self.assertEqual(self.commands("hooks"), [["connect", "--store", str(self.store)]])
        self.assertEqual(self.commands("codex"), [["connect", "--store", str(self.store)]])

    def test_setup_again_after_a_remove_connects_what_was_answered(self):
        self.tool("install", "--codex", "--claude-hooks")
        self.tool("remove")
        self.assertIsNone(self.programs.entry)                          # Claude Code's tools were taken away
        self.programs.ran.clear()
        code, out = self.tool("install")
        self.assertEqual(code, 0, out)
        self.assertEqual(self.commands("claude")[-1][:5], ["mcp", "add", "--scope", "user", "chronicle"])
        self.assertEqual(self.commands("hooks"), [["connect", "--store", str(self.store)]])
        self.assertEqual(self.commands("codex"), [["connect", "--store", str(self.store)]])

    def test_setup_again_after_a_remove_keeps_a_no(self):
        self.tool("install", "--codex", "--no-claude")
        self.tool("remove")
        self.programs.ran.clear()
        code, out = self.tool("install")
        self.assertEqual(code, 0, out)
        self.assertEqual((self.commands("claude"), self.commands("hooks")), ([], []))
        self.assertEqual(self.commands("codex"), [["connect", "--store", str(self.store)]])
        self.assertIn(self.LEFT_OUT, out)

    def test_one_projects_codex_is_kept_for_the_update_status_and_remove(self):
        project = str(self.project)
        self.tool("install", "--codex-project", project)
        self.programs.ran.clear()
        code, out = self.tool("install")
        self.assertEqual(code, 0, out)
        self.assertEqual(self.commands("codex"), [["connect", "--store", str(self.store), "--project", project]])
        self.programs.ran.clear()
        _code, out = self.tool("status")
        self.assertEqual(self.commands("codex"), [["status", "--project", project]])
        self.assertIn("Codex:        connected, for the Codex sessions in %s\n" % project, out)
        self.programs.codex_answers["status"] = (1, "  Tool server   not connected")
        _code, out = self.tool("status")
        self.assertIn("Codex:        not connected for the Codex sessions in %s. To connect them, run install again.\n"
                      % project, out)
        self.programs.ran.clear()
        self.tool("remove")
        self.assertEqual(self.commands("codex"), [["disconnect", "--project", project]])

    def test_an_answer_given_again_takes_the_place_of_the_one_kept(self):
        self.tool("install", "--no-claude", "--codex-project", str(self.project))
        self.tool("install", "--claude-hooks", "--codex")
        self.assertEqual(self.kept(), {"claude": "yes", "codex": "every"})
        self.programs.ran.clear()
        code, out = self.tool("install")
        self.assertEqual(code, 0, out)
        self.assertEqual(self.commands("hooks"), [["connect", "--store", str(self.store)]])
        self.assertEqual(self.commands("codex"), [["connect", "--store", str(self.store)]])     # every session now

    def test_one_projects_folder_wins_over_every_session_on_the_same_line(self):
        """--codex-project with --codex, in either order: that project's folder is kept and connected, never every Codex
        session (given_answers; no test held it before this one)."""
        project = str(self.project)
        for line in (["--codex", "--codex-project", project], ["--codex-project", project, "--codex"]):
            with self.subTest(line=line):
                self.programs.ran.clear()
                code, out = self.tool("install", *line)
                self.assertEqual(code, 0, out)
                self.assertEqual(self.commands("clients"), [["--store", str(self.store), "--codex", project]])
                self.assertEqual(self.kept(), {"codex": project})
                self.assertEqual(self.commands("codex"), [["connect", "--store", str(self.store), "--project",
                                                           project]])

    def test_an_answer_the_program_refuses_stops_setup_before_anything_is_set_up_or_connected(self):
        code, out = self.tool("install", "--codex-project", "storefront")              # not a full path
        self.assertEqual(code, 1)
        self.assertIn("Setup stopped: the answers about Claude Code and Codex could not be kept:\nchronicle: the "
                      "project folder must be an absolute path, got 'storefront'", out)
        self.assertEqual((self.commands("local"), self.commands("claude"), self.commands("codex")), ([], [], []))

    def test_an_update_an_answer_is_refused_on_starts_the_service_it_stopped_again(self):
        """The update stops the service first, so that it comes back on the new code; a refused answer stops setup
        before local setup brings it back, so it is started again, and said."""
        self.tool("install")
        self.assertTrue(self.programs.service_up)
        self.programs.ran.clear()
        code, out = self.tool("install", "--codex-project", "storefront")
        self.assertEqual(code, 1)
        self.assertIn("Setup stopped: the answers about Claude Code and Codex could not be kept:\nchronicle: the "
                      "project folder must be an absolute path, got 'storefront'\nChronicle's service, stopped for "
                      "the update, was started again.\n", out)
        self.assertEqual(self.commands("local"), [["stop", "--store", str(self.store)],
                                                  ["start", "--store", str(self.store)]])
        self.assertTrue(self.programs.service_up)
        self.assertEqual((self.commands("claude"), self.commands("codex")), ([], []))

    def test_a_service_that_does_not_start_again_is_said(self):
        self.tool("install")
        self.programs.start_answer = (1, "chronicle: the service was started and did not answer within 20 seconds. "
                                         "Its log is %s" % (self.store / "local.log"))
        code, out = self.tool("install", "--codex-project", "storefront")
        self.assertEqual(code, 1)
        self.assertIn("got 'storefront'\nChronicle's service, stopped for the update, did not start again:\n"
                      "chronicle: the service was started and did not answer within 20 seconds. Its log is %s\n"
                      % (self.store / "local.log"), out)

    def test_a_refused_answer_never_starts_a_service_that_was_not_running(self):
        """Only the service this install stopped is started again: not one its owner stopped, nor one a remove
        took away."""
        self.tool("install")
        self.programs.service_up = False                                # stopped by its owner: chronicle local stop
        for before in ("stopped", "removed"):
            with self.subTest(before):
                if before == "removed":
                    self.tool("remove")
                self.programs.ran.clear()
                code, out = self.tool("install", "--codex-project", "storefront")
                self.assertEqual(code, 1)
                self.assertIn("got 'storefront'\n", out)
                self.assertNotIn("Chronicle's service", out)
                self.assertEqual(self.commands("local"), [["stop", "--store", str(self.store)]])
                self.assertFalse(self.programs.service_up)

    def test_status_says_what_is_kept_and_how_to_connect_what_was_left_out(self):
        self.tool("install", "--no-claude", "--codex")
        (self.home / ".codex").mkdir()
        _code, out = self.tool("status")
        self.assertIn("Claude Code:  not connected, as answered at install (--no-claude). To connect it, run install "
                      "again with --claude-hooks.\n", out)
        self.assertIn("Answers:      Claude Code no, Codex for every session. Install keeps them.\n", out)
        self.tool("install", "--claude-hooks", "--codex-project", str(self.project))
        _code, out = self.tool("status")
        self.assertIn("Answers:      Claude Code yes, Codex for the sessions in %s. Install keeps them.\n"
                      % self.project, out)

    def test_a_cloud_update_keeps_a_no_to_claude_code(self):
        self.tool("install", "--cloud", "--no-claude", "--codex")
        where = self.store / "settings.json"                            # then the person's own cloud setup
        saved = json.loads(where.read_text(encoding="utf-8"))
        saved["local"].update({"cloud": "https://chronicle-abcd.onrender.com", "token": "file"})
        where.write_text(json.dumps(saved), encoding="utf-8")
        self.programs.ran.clear()
        code, out = self.tool("install")
        self.assertEqual(code, 0, out)
        self.assertEqual(self.commands("claude"), [])
        self.assertEqual(self.commands("codex"), [["connect", "--store", str(self.store)]])


class WindowsInstallTests(SetupCase):
    platform = "win32"

    def test_the_program_folder_is_laid_out_as_windows_does_and_commands_are_quoted_for_it(self):
        self.programs.claude_here = False
        spaced = self.home / "Some One"                                  # a home folder with a space, as is common
        code, out = self.tool("install", "--store", str(spaced))
        python = spaced / "program" / "Scripts" / "python.exe"
        self.assertTrue(python.exists())
        self.assertIn("claude mcp add --scope user chronicle -- %s -m parsica_chronicle mcp --store %s"
                      % (subprocess.list2cmdline([str(python)]), subprocess.list2cmdline([str(spaced)])), out)
        self.assertIn('"%s" local open' % (spaced / "program" / "Scripts" / "chronicle.exe"), out)   # Windows' quotes

    def test_a_line_to_type_that_begins_with_a_quoted_path_has_the_call_operator(self):
        """In PowerShell, which Windows opens as its terminal, a line that begins with a quoted path is read as text and
        not run, and a folder with a space in its name quotes the path: here the store folder, as a home folder named so
        would, and a Python under C:\\Program Files. Each line setup prints for a person to type that begins so has &
        and a space in front: the journal in a browser, what is set up, and the three for the conversation copies. The
        one for Claude Code begins with the word claude, and has none."""
        self.programs.claude_here = False
        spaced = self.home / "Some One"
        chronicle = subprocess.list2cmdline([str(spaced / "program" / "Scripts" / "chronicle.exe")])
        store = subprocess.list2cmdline([str(spaced)])
        python = "C:\\Program Files\\Python313\\python.exe"
        with mock.patch.object(sys, "executable", python):
            _code, out = self.tool("install", "--store", str(spaced))
        here = subprocess.list2cmdline([str(Path(setup_tool.__file__).resolve())])
        self.assertIn("\n- The journal in a browser:  & %s local open --store %s\n" % (chronicle, store), out)
        self.assertIn('\n- What is set up:            & "%s" %s status --store %s\n' % (python, here, store), out)
        self.assertIn(" To turn them off, run & %s copies off --store %s, then & %s local stop --store %s and & %s"
                      " local start --store %s.\n" % (chronicle, store, chronicle, store, chronicle, store), out)
        self.assertIn("\n  claude mcp add --scope user chronicle -- ", out)       # it begins with a word
        self.assertNotIn("& claude", out)

    def test_a_windows_line_is_quoted_word_for_word_as_the_program_quotes_it(self):
        """The setup tool stands alone, so it has PowerShell's rule a second time (extras.py has the first). The two
        never differ: a home folder with an apostrophe, a comma, a dollar sign or a backquote in its name gets the
        same line from both, and so does a plain one."""
        self.assertEqual((setup_tool.PLAIN.pattern, setup_tool.SINGLE, setup_tool.DOUBLE),
                         (extras._PLAIN.pattern, extras._SINGLE, extras._DOUBLE))
        tail = "\\.chronicle\\program\\Scripts\\chronicle.exe"
        for home in ("C:\\Users\\you", "C:\\Users\\Some One", "C:\\Users\\O'Brien", "C:\\Users\\Smith,John",
                     "C:\\Users\\Ann $dev", "C:\\Users\\tick`s", "C:\\Users\\O'Brien $x", "C:\\Users\\R&D (new)"):
            words = [home + tail, "cloud", "setup", "--store", home, "--code", home + "\\Parsica-Chronicle"]
            with self.subTest(home=home):
                self.assertEqual(setup_tool.join(words), extras.quoted(words, windows=True))
                self.assertEqual(setup_tool.to_type(words), extras.typed(words, windows=True))
                self.assertEqual(setup_tool.to_type(["claude", "mcp", "add", home]),
                                 extras.typed(["claude", "mcp", "add", home], windows=True))
        self.assertEqual(setup_tool.to_type(["C:\\Users\\Ann $dev" + tail, "local", "open"]),
                         "& 'C:\\Users\\Ann $dev" + tail + "' local open")
        self.assertEqual(setup_tool.to_type(["C:\\Users\\O'Brien" + tail, "local", "open"]),
                         "& \"C:\\Users\\O'Brien" + tail + "\" local open")

    def test_the_cloud_line_to_type_has_the_call_operator_too(self):
        """The one line a Chronicle in the cloud leaves for the person's own terminal, from the same finding."""
        spaced = self.home / "Some One"
        code, out = self.tool("install", "--cloud", "--store", str(spaced))
        self.assertEqual(code, 0, out)
        line = subprocess.list2cmdline([str(spaced / "program" / "Scripts" / "chronicle.exe"), "cloud", "setup",
                                        "--store", str(spaced), "--code", str(setup_tool.SOURCE)])
        self.assertIn("\n  & %s\n" % line, out)

    def test_the_testers_guide_gives_each_line_as_setup_prints_it(self):
        """The testers' guide told a person on Windows to type & in front of a line setup prints when it begins with a
        quotation mark. Setup prints the & itself now, and one more typed in front of it would make two, so each of the
        guide's four places says to type or hand over the line as printed, and its example is the line setup prints for
        that path."""
        guide = " ".join((ROOT / "docs" / "testers.md").read_text(encoding="utf-8").split())
        line = setup_tool.to_type(["C:\\Users\\Jane Doe\\.chronicle\\program\\Scripts\\chronicle.exe", "local",
                                   "open"])
        self.assertEqual(line, '& "C:\\Users\\Jane Doe\\.chronicle\\program\\Scripts\\chronicle.exe" local open')
        for said in ("On Windows, setup puts the `& ` in front of each line it prints that begins with such a path, so "
                     "type the line as setup printed it, `& ` and all: `%s`. Do not add a second one." % line,
                     "run the line as setup printed it. On Windows it may begin with `& `: that is part of the line",
                     "Run it in your terminal as it was printed, with the `& ` in front if setup put one there,",
                     "Hand over every line as setup printed it: on Windows, setup puts `& ` in front of a line that "
                     "begins with a quotation mark, as PowerShell needs, so keep it, and never add a second one."):
            with self.subTest(said=said[:50]):
                self.assertIn(said, guide)
        self.assertNotIn("type `& ` in front", guide)

    def test_a_line_with_no_quote_first_is_left_as_it_is(self):
        """A path with no space in it is not quoted, and a quoted word after the first needs no call operator. On
        macOS and Linux a line is never given one."""
        self.programs.claude_here = False
        _code, out = self.tool("install")                                 # the usual store, in a home with no space
        chronicle = self.store / "program" / "Scripts" / "chronicle.exe"
        self.assertNotIn(" ", str(chronicle))
        self.assertIn("\n- The journal in a browser:  %s local open\n" % chronicle, out)
        self.assertEqual(setup_tool.to_type(["C:\\Chronicle\\chronicle.exe", "copies", "off", "--store",
                                             "C:\\Some One\\.chronicle"]),
                         'C:\\Chronicle\\chronicle.exe copies off --store "C:\\Some One\\.chronicle"')
        for platform in ("darwin", "linux"):
            with self.subTest(platform=platform), mock.patch.object(setup_tool, "PLATFORM", platform):
                self.assertEqual(setup_tool.to_type(["/Users/Some One/.chronicle/program/bin/chronicle", "local",
                                                     "open"]),
                                 "'/Users/Some One/.chronicle/program/bin/chronicle' local open")


# ---------------------------------------------------------------------- the setup tool: status and remove

class StatusTests(SetupCase):
    def test_before_setup(self):
        code, out = self.tool("status")
        self.assertEqual(code, 1)
        self.assertIn("This code:    Chronicle %s, %s\n" % (parsica_chronicle.__version__, ROOT), out)
        self.assertIn("Program:      not set up on this computer yet.", out)

    def test_a_running_setup_says_what_runs_and_that_claude_code_is_connected(self):
        self.tool("install")
        self.programs.ran.clear()
        code, out = self.tool("status")
        self.assertEqual(code, 0)
        self.assertIn("Program:      Chronicle %s, in %s\n" % (parsica_chronicle.__version__, self.store / "program"), out)
        self.assertIn("  Running              yes\n", out)
        self.assertIn("Claude Code:  connected, for every project\n", out)

    def test_a_stopped_service_stays_stopped(self):
        self.tool("install")
        self.programs.service_up = False
        self.programs.status_answer = (1, "  Running              no")
        self.programs.ran.clear()
        code, out = self.tool("status")
        self.assertEqual(code, 1)
        self.assertEqual(self.commands("claude"), [])                     # asking Claude Code would start it
        self.assertFalse(self.programs.service_up)
        self.assertIn("Claude Code:  not checked while the service is stopped: checking would start it\n", out)

    def test_a_program_older_than_this_code_says_to_update(self):
        self.tool("install")
        self.programs.installed = "0.9.0"
        _code, out = self.tool("status")
        self.assertIn("Chronicle 0.9.0, in %s. This copy of the code is %s: run install to update it."
                      % (self.store / "program", parsica_chronicle.__version__), out)

    def test_a_program_folder_whose_python_has_gone(self):
        self.tool("install")
        self.programs.program_broken = True
        code, out = self.tool("status")
        self.assertEqual(code, 1)
        self.assertIn("but the Python it was made with has gone. Run install again to rebuild it.", out)


class RemoveTests(SetupCase):
    def test_claude_codes_connection_goes_first_then_the_service_and_the_store_stays(self):
        self.tool("install")
        self.programs.ran.clear()
        code, out = self.tool("remove")
        self.assertEqual(code, 0)
        order = [argv[1:4] if argv[0] == self.programs.claude else argv[3:5] for argv in self.programs.ran
                 if argv[0] == self.programs.claude or argv[1:4] == ["-m", "parsica_chronicle", "local"]]
        self.assertEqual(order, [["mcp", "get", "chronicle"], ["mcp", "remove", "chronicle"], ["local", "remove"]])
        self.assertFalse(self.programs.service_up)                        # not started again by the check
        self.assertIsNone(self.programs.entry)
        self.assertIn("Claude Code:  Chronicle's connection was removed\n", out)
        self.assertIn("Your store was not touched.", out)
        self.assertIn("Program:      %s is still there." % (self.store / "program"), out)
        self.assertTrue((self.store / "program").exists())

    def test_another_tool_server_named_chronicle_is_left_alone(self):
        self.tool("install")
        self.programs.entry = ("User config (available in all your projects)", "npx", "-y some-other-chronicle")
        _code, out = self.tool("remove")
        self.assertIn("its tool server named chronicle is not Chronicle, so it was left alone", out)
        self.assertIsNotNone(self.programs.entry)

    def test_with_nothing_set_up(self):
        code, out = self.tool("remove")
        self.assertEqual(code, 0)
        self.assertIn("Claude Code:  it was not connected\n", out)
        self.assertIn("Service:      there is no working Chronicle program in %s to stop it with\n"
                      % (self.store / "program"), out)
        self.assertIn("Store:        %s was not touched.\n" % self.store, out)


# What the tool says after the line for Fly.io. A second app at Fly.io is the person's money, so that line asks
# before it makes one, and the tool says so first, and what to answer for a Chronicle that already runs.
MAKES_A_NEW_ONE = ("Before it makes anything it asks \"Make a new one?\": a new Chronicle is a paid machine on your "
                   "Fly.io account, and pressing Enter there makes nothing. If yours already runs, made from another "
                   "computer, answer no: it then gives the line that connects this computer to yours.")


class CloudInstallTests(SetupCase):
    """The setup tool for a Chronicle in the cloud: the program and the connections, no service on this computer,
    and the one line the person runs in their own terminal, where the token is pasted."""

    ADDRESS = "https://chronicle-abcd.onrender.com"

    def connected_to_the_cloud(self):
        (self.store / "settings.json").write_text(json.dumps({"local": {"cloud": self.ADDRESS, "token": "file"}}),
                                                  encoding="utf-8")

    def test_a_cloud_install_connects_claude_code_runs_nothing_here_and_hands_over_the_terminal_line(self):
        code, out = self.tool("install", "--cloud")
        self.assertEqual(code, 0, out)
        self.assertEqual(self.commands("local"), [])                      # no service set up or started here
        self.assertEqual(self.commands("claude")[-1][:5], ["mcp", "add", "--scope", "user", "chronicle"])
        self.assertIn("One step is yours, in your own terminal, not in this session", out)
        line = setup_tool.join([setup_tool.chronicle_command(self.store / "program"), "cloud", "setup", "--code",
                                setup_tool.SOURCE])
        self.assertIn("  %s\n" % line, out)                               # quoted as the tool quotes, on any system
        self.assertIn("at a hidden prompt", out)
        self.assertIn("At Fly.io it makes it for you with Fly.io's own tool, and nothing is pasted.", out)

    def test_the_token_store_goes_on_the_terminal_line(self):
        _code, out = self.tool("install", "--cloud", "--token-store", "keychain")
        self.assertIn("cloud setup --token-store keychain --code ", out)

    def test_with_no_host_named_the_line_asks_and_fly_io_is_said_first(self):
        _code, out = self.tool("install", "--cloud")
        self.assertNotIn("--host", out)
        self.assertNotIn("Fly.io:", out)                                  # fly is looked for only when Fly.io was named
        self.assertNotIn("Make a new one?", out)                          # this line asks whether one already runs
        self.assertIn("It asks where your Chronicle runs. At Fly.io it makes it for you with Fly.io's own tool, and "
                      "nothing is pasted. At Render it asks for its web address, then for its token at a hidden "
                      "prompt, and checks both.\n", out)

    def test_the_host_the_person_named_goes_on_the_terminal_line_which_then_never_asks_where(self):
        chronicle = setup_tool.chronicle_command(self.store / "program")
        code, out = self.tool("install", "--cloud", "--host", "fly")
        self.assertEqual(code, 0, out)
        self.assertIn("  %s\n" % setup_tool.join([chronicle, "cloud", "setup", "--host", "fly", "--code",
                                                  setup_tool.SOURCE]), out)
        self.assertIn("It is the line for Fly.io, so it does not ask where your Chronicle runs. At Fly.io it makes it "
                      "for you with Fly.io's own tool, and nothing is pasted.\n", out)
        self.assertIn(MAKES_A_NEW_ONE + "\n", out)
        self.assertNotIn("At Render", out)
        code, out = self.tool("install", "--cloud", "--host", "render")
        self.assertEqual(code, 0, out)
        self.assertIn("  %s\n" % setup_tool.join([chronicle, "cloud", "setup", "--host", "render"]), out)   # no --code
        self.assertIn("It is the line for Render, so it does not ask where your Chronicle runs. At Render it asks for "
                      "its web address, then for its token at a hidden prompt, and checks both. If it is not made "
                      "there yet, press Enter at the address, and it says how to make it.\n", out)
        self.assertNotIn("Fly.io", out.split("One step is yours")[1])
        self.assertNotIn("Make a new one?", out)                          # Render's is made in the browser
        self.assertNotIn("Fly.io:", out)
        _code, out = self.tool("install", "--host", "fly", "--token-store", "keychain")
        self.assertIn("cloud setup --host fly --token-store keychain --code ", out)

    def test_a_host_named_is_a_cloud_install_with_or_without_the_cloud_flag(self):
        code, out = self.tool("install", "--host", "render")
        self.assertEqual(code, 0, out)
        self.assertEqual(self.commands("local"), [])                      # no service set up or started here
        self.assertIn("One step is yours, in your own terminal, not in this session", out)

    def test_a_host_named_does_not_turn_a_local_service_into_a_cloud_one(self):
        self.store.mkdir(mode=0o700)
        (self.store / "settings.json").write_text(json.dumps({"local": {"port": 24766, "token": "file"}}),
                                                  encoding="utf-8")
        for host in setup_tool.HOSTS:
            with self.subTest(host=host):
                code, out = self.tool("install", "--host", host)
                self.assertEqual(code, 1)
                self.assertIn("runs on this computer as a local service", out)
        self.assertEqual(self.programs.ran, [])                           # nothing was installed or connected

    def test_a_host_named_once_the_cloud_is_connected_changes_nothing(self):
        """A run taken up again: the address and the token are kept, so the install asks nothing and hands over no
        line, whichever host is named."""
        self.tool("install", "--cloud")
        self.connected_to_the_cloud()
        self.programs.ran.clear()
        code, out = self.tool("install", "--host", "fly")
        self.assertEqual(code, 0, out)
        self.assertEqual(self.commands("cloud"), [["setup", "--store", str(self.store)],
                                                  ["status", "--store", str(self.store)]])
        self.assertNotIn("One step is yours", out)
        self.assertNotIn("Fly.io:", out)

    def test_for_fly_io_it_says_first_whether_fly_is_here_and_how_to_install_it(self):
        """The person's line stops where Fly.io's own tool is missing, so the install says so before the line, with
        the line Fly.io's documentation installs it with: the coding agent installs it first."""
        code, out = self.tool("install", "--host", "fly")
        self.assertEqual(code, 0, out)
        home = self.home / ".fly" / "bin"
        self.assertIn("Fly.io:       its own tool, fly, is not on this computer: not on the PATH, nor in %s, where "
                      "Fly.io's installer puts it. Chronicle's line for Fly.io stops without it. Fly.io's own "
                      "documentation installs it with:\n  curl -L https://fly.io/install.sh | sh\n"
                      "Run that line, then this one, which looks again:\n  %s\n"
                      % (home, setup_tool.join([sys.executable, TOOL, "fly"])), out)
        self.assertLess(out.index("Fly.io:"), out.index("One step is yours"))
        self.programs.in_folders.add(str(home / "flyctl"))                # installed, in the window it was run from
        code, out = self.tool("install", "--host", "fly")
        self.assertIn("Fly.io:       its own tool, fly, is on this computer: %s\n" % (home / "flyctl"), out)
        self.assertNotIn("install.sh", out)
        self.assertLess(out.index("Fly.io:"), out.index("One step is yours"))

    def test_a_local_service_here_is_not_turned_into_a_cloud_one(self):
        self.store.mkdir(mode=0o700)
        (self.store / "settings.json").write_text(json.dumps({"local": {"port": 24766, "token": "file"}}),
                                                  encoding="utf-8")
        code, out = self.tool("install", "--cloud")
        self.assertEqual(code, 1)
        self.assertIn("runs on this computer as a local service", out)
        self.assertEqual(self.programs.ran, [])                           # nothing was installed or connected

    def test_once_the_cloud_is_connected_install_says_how_it_stands(self):
        self.tool("install", "--cloud")
        self.connected_to_the_cloud()
        self.programs.ran.clear()
        code, out = self.tool("install")                                  # an update: no flag needed
        self.assertEqual(code, 0, out)
        self.assertEqual(self.commands("cloud"), [["setup", "--store", str(self.store)],     # asks nothing now
                                                  ["status", "--store", str(self.store)]])
        self.assertEqual([argv for argv in self.commands("local") if argv[0] != "stop"], [])
        self.assertIn("Cloud:        connected to %s" % self.ADDRESS, out)
        self.assertNotIn("One step is yours", out)

    def test_install_after_remove_switches_the_connection_back_on(self):
        self.tool("install", "--cloud")
        (self.store / "settings.json").write_text(json.dumps({"local": {"cloud": self.ADDRESS, "token": "file",
                                                                        "removed": True}}), encoding="utf-8")
        self.programs.ran.clear()
        code, out = self.tool("install")
        self.assertEqual(code, 0, out)
        self.assertIn(["setup", "--store", str(self.store)], self.commands("cloud"))    # it asks nothing then

    def test_status_and_remove_use_the_cloud_commands(self):
        self.tool("install", "--cloud")
        self.connected_to_the_cloud()
        self.programs.ran.clear()
        code, out = self.tool("status")
        self.assertEqual(code, 0, out)
        self.assertEqual(self.commands("cloud"), [["status", "--store", str(self.store)]])
        self.assertIn("Claude Code:  connected, for every project", out)
        self.programs.ran.clear()
        code, out = self.tool("remove")
        self.assertEqual(code, 0, out)
        self.assertEqual(self.commands("cloud"), [["remove", "--store", str(self.store)]])
        self.assertEqual([argv for argv in self.commands("local")], [])
        self.assertIsNone(self.programs.entry)                            # Claude Code's connection taken away


class FlyToolTests(SetupCase):
    """The setup tool's fly action: whether Fly.io's own tool is on this computer, and the line Fly.io's
    documentation gives to install it on this system, which a coding agent runs before the person's own line."""

    def line(self, platform, brew=False):
        self.programs.on_path = {"/opt/homebrew/bin/brew"} if brew else set()
        with mock.patch.object(setup_tool, "PLATFORM", platform):
            return setup_tool.fly_install_line()

    def test_it_says_where_fly_is_by_either_name_the_path_first(self):
        code, out = self.tool("fly")
        self.assertEqual(code, 1)
        self.assertIn("is not on this computer", out)
        installed = self.home / ".fly" / "bin"
        self.programs.in_folders.add(str(installed / "flyctl"))          # all Windows' installer is sure to leave
        self.assertEqual(self.tool("fly"), (0, "Fly.io:       its own tool, fly, is on this computer: %s\n"
                                            % (installed / "flyctl")))
        self.programs.in_folders.add(str(installed / "fly"))             # fly before flyctl, as on the PATH
        self.assertIn("is on this computer: %s\n" % (installed / "fly"), self.tool("fly")[1])
        self.programs.on_path.add("/usr/local/bin/flyctl")
        self.assertIn("is on this computer: /usr/local/bin/flyctl\n", self.tool("fly")[1])
        self.programs.on_path.add("/usr/local/bin/fly")
        self.assertIn("is on this computer: /usr/local/bin/fly\n", self.tool("fly")[1])

    def test_it_looks_where_flyctl_install_names_first_as_the_program_does(self):
        for named in (None, str(self.home / "tools" / "flyio"), str(self.home / ".fly"), "  "):
            with self.subTest(named=named), mock.patch.dict(os.environ):
                os.environ.pop("FLYCTL_INSTALL", None)
                if named is not None:
                    os.environ["FLYCTL_INSTALL"] = named
                self.assertEqual(setup_tool.fly_folders(), fly.fly_folders())
        with mock.patch.dict(os.environ, {"FLYCTL_INSTALL": str(self.home / "tools" / "flyio")}):
            self.programs.in_folders = {str(self.home / ".fly" / "bin" / "fly"),
                                        str(self.home / "tools" / "flyio" / "bin" / "flyctl")}
            self.assertEqual(setup_tool.find_fly(), str(self.home / "tools" / "flyio" / "bin" / "flyctl"))

    def test_each_system_gets_the_line_fly_ios_documentation_gives_it_as_the_program_gives_it(self):
        self.assertEqual((setup_tool.FLY_INSTALL_BREW, setup_tool.FLY_INSTALL_WINDOWS, setup_tool.FLY_INSTALL_SCRIPT),
                         (fly.INSTALL["darwin"], fly.INSTALL["win32"], fly.INSTALL_ELSEWHERE))
        self.assertEqual(sorted(fly.INSTALL), ["darwin", "win32"])        # every system the program has a line for
        for platform, brew in (("darwin", True), ("darwin", False), ("linux", True), ("linux", False),
                               ("win32", False), ("freebsd14", False)):
            with self.subTest(platform=platform, brew=brew):
                with mock.patch.object(fly.sys, "platform", platform), mock.patch.object(
                        fly.shutil, "which", lambda name, **_: "/opt/homebrew/bin/brew" if brew else None):
                    programs = fly.install_line()
                self.assertEqual(self.line(platform, brew), programs)
        self.assertEqual(self.line("darwin", brew=True), "brew install flyctl")
        self.assertEqual(self.line("darwin"), "curl -L https://fly.io/install.sh | sh")

    def test_the_hosts_are_the_programs_fly_io_first(self):
        self.assertEqual(setup_tool.HOSTS, remote.HOSTS)
        self.assertEqual(setup_tool.HOSTS[0], "fly")


# ---------------------------------------------------------------------- the skill

class SkillTests(unittest.TestCase):
    def setUp(self):
        self.text = SKILL.read_text(encoding="utf-8")
        front, _, self.body = self.text.partition("\n---\n")
        self.front = dict(line.split(": ", 1) for line in front.strip("-\n").splitlines())

    def test_it_is_found_by_what_a_person_asks(self):
        self.assertEqual(self.front["name"], "setup")
        for words in ("set up", "update", "repair", "remove", "not set up yet", "versions differ"):
            self.assertIn(words, self.front["description"])

    def test_it_runs_the_setup_tool_beside_it(self):
        self.assertTrue(TOOL.exists())
        self.assertIn('python3 "${CLAUDE_SKILL_DIR}/chronicle_setup.py" install --token-store file --backups rolling',
                      self.body)
        for action in ("status", "remove"):
            self.assertIn('python3 "${CLAUDE_SKILL_DIR}/chronicle_setup.py" ' + action, self.body)
        for flag in ("--codex", "--codex-project"):                      # Codex, when this computer has it
            self.assertIn("`" + flag + "`", self.body)
            self.assertIn(flag, TOOL.read_text(encoding="utf-8"))

    def test_its_choices_are_the_tools_with_the_same_defaults_first(self):
        token_choices = re.findall(r"^   - `(\w+)`", self.body.split("2. **How should")[0], re.M)
        backup_choices = re.findall(r"^   - `(\w+)`", self.body.split("2. **How should")[1].split("## 2.")[0], re.M)
        self.assertEqual(tuple(token_choices), setup_tool.TOKEN_STORES)
        self.assertEqual(tuple(backup_choices), setup_tool.BACKUPS)
        self.assertEqual(local.DEFAULT_TOKEN_STORE, token_choices[0])
        self.assertEqual(backup.DEFAULT_POLICY, backup_choices[0])

    def test_it_offers_the_cloud_and_never_handles_the_clouds_token(self):
        self.assertIn("in the cloud", self.front["description"])
        self.assertIn('python3 "${CLAUDE_SKILL_DIR}/chronicle_setup.py" install --cloud --token-store file', self.body)
        self.assertIn("--cloud", TOOL.read_text(encoding="utf-8"))
        self.assertIn("Never run `chronicle cloud setup` yourself, never read the token file", self.body)

    def test_it_offers_this_computer_and_the_cloud_side_by_side_and_chooses_neither(self):
        """The cloud is the more useful one, and it is offered as that, beside this computer, the free one,
        as the documents offer them. The skill used to call this computer the default, and what most people want.
        It is the person's money, so the agent never chooses the cloud for them."""
        step = self.body.split("\n## 0. On this computer, or in the cloud\n")[1].split("\n## ")[0]
        flat = " ".join(step.split())
        self.assertNotIn("is the default, and what most people want", self.body)
        self.assertIn("**should Chronicle run on this computer, or in the cloud, in an account of their own?** Offer "
                      "the two side by side, and say what each gives:", flat)
        self.assertIn("- **On this computer:** free, and nothing leaves it while the background work is off. "
                      "Chronicle's docs/background.md says what that work is.", flat)
        self.assertIn("- **In the cloud, in an account of their own:** the more useful one. Claude on the web, their "
                      "phone and ChatGPT reach their journal too.", flat)
        self.assertLess(step.index("**On this computer:**"), step.index("**In the cloud, in an account of their own:**"))
        self.assertIn("that hosting service bills them for it each month", flat)
        self.assertIn("Neither is the default, so do not choose for them.", flat)
        self.assertIn("Never choose the cloud for them: it is their money.", flat)
        self.assertIn("Where Chronicle runs, in step 0, has no usual one: that choice is theirs.",
                      " ".join(self.body.split()))
        top = " ".join(self.body.split("\n## Who you are helping\n")[0].split())
        self.assertIn("It runs in one of two places, and the person chooses which, in step 0: on this computer, or in "
                      "the cloud, in an account of their own.", top)

    def test_nothing_leaves_this_computer_only_while_the_background_work_is_off(self):
        """The background work sends what it reads to a model the person pays for, so "nothing leaves it" holds
        only while that work is off. The condition goes in the same few words wherever the line is said, and
        the documents say it as "free, and nothing leaves it while the background work is off", with the background
        page linked. The skill has no links, so it names the page."""
        flat = " ".join(self.body.split())
        condition = " while the background work is off"
        for claim in ("nothing leaves it", "stays on this computer"):
            self.assertIn(claim + condition + ".", flat)
            self.assertEqual(re.findall(re.escape(claim) + "(?!" + re.escape(condition) + ")", flat), [], claim)
        self.assertIn("free, and nothing leaves it while the background work is off. Chronicle's docs/background.md "
                      "says what that work is.", flat)
        self.assertTrue((ROOT / "docs" / "background.md").is_file())

    def test_in_the_cloud_it_passes_on_the_host_the_person_named(self):
        """The message a person pastes names where their Chronicle runs. The skill hands that to the setup tool, whose
        line for the person's terminal then never asks where it should run."""
        steps = self.body.split("\n## Chronicle in the cloud\n")[1].split("\n## ")[0]
        flat = " ".join(steps.split())
        for host in setup_tool.HOSTS:
            with self.subTest(host=host):
                self.assertIn("`--host %s`" % host, steps)
        self.assertIn('as the message they pasted may name it ("at Fly.io", "at Render"), and do not ask again what '
                      "they already said", flat)
        self.assertIn("With `--host`, the line it hands over carries it, and never asks them where their Chronicle "
                      "runs.", flat)
        self.assertIn("Without `--host` on it, it asks whether their Chronicle is already running and, when it is not, "
                      "where it should run: Enter there takes Fly.io.", flat)
        self.assertIn("--host", TOOL.read_text(encoding="utf-8"))

    def test_a_chronicle_already_running_at_fly_io_is_never_made_a_second_time(self):
        """A second Chronicle at Fly.io is the person's money. Their own line for Fly.io asks before it makes one,
        so the skill does not ask it for them. It leaves --host fly off when they said theirs already runs: their
        line then asks, connects and makes nothing. And it tells them what the line for Fly.io asks first."""
        steps = self.body.split("\n## Chronicle in the cloud\n")[1].split("\n## ")[0]
        flat = " ".join(steps.split())
        self.assertNotIn("is this the first computer they connect", flat)        # their own line asks, not the agent
        skips = ("When they said their Chronicle at Fly.io already runs, made from another computer, skip this step: "
                 "nothing is made then, so fly is not needed.")
        self.assertIn(skips, flat)
        self.assertLess(flat.index(skips), flat.index('chronicle_setup.py" fly'))
        self.assertIn("Leave `--host fly` off when they said their Chronicle at Fly.io already runs, made from another "
                      "computer: their line then asks first whether their Chronicle is already running, they answer "
                      "`y`, and it connects this computer to it by its address and its token, and makes nothing. You "
                      "need not ask them which it is. Their line with `--host fly` asks them itself, before it makes "
                      "anything.", flat)
        self.assertIn("At Fly.io it says first that it is about to make a new Chronicle, a paid machine on their own "
                      "Fly.io account, and how to connect to one that already runs instead, and asks \"Make a new "
                      "one? [y/N]\". Enter there is no, and makes nothing. After a `y` it makes the Chronicle for "
                      "them", flat)

    def test_what_the_skill_says_the_persons_line_asks_is_what_it_asks(self):
        """The skill quotes the question of the line for Fly.io, and says what Enter does at Render's address. Both
        are the program's own words."""
        steps = " ".join(self.body.split("\n## Chronicle in the cloud\n")[1].split("\n## ")[0].split())
        source = (ROOT / "src" / "parsica_chronicle" / "fly.py").read_text(encoding="utf-8")
        self.assertIn('remote._yes("Make a new one?", False)', source)
        self.assertIn("a paid machine", fly.NEW_ONE)
        self.assertIn("At Render it asks for its web address at once, where Enter alone says it is not made yet and "
                      "shows how to make it, then for the token at a hidden prompt", steps)
        self.assertIn('" (press Enter if it is not made yet)" if not_made',
                      (ROOT / "src" / "parsica_chronicle" / "remote.py").read_text(encoding="utf-8"))

    def test_for_fly_io_it_installs_fly_first_and_touches_nothing_else_of_fly_ios(self):
        steps = self.body.split("\n## Chronicle in the cloud\n")[1].split("\n## ")[0]
        look = 'python3 "${CLAUDE_SKILL_DIR}/chronicle_setup.py" fly\n'
        self.assertIn(look, steps)
        self.assertLess(steps.index(look), steps.index("chronicle_setup.py\" install --cloud"))    # before the install
        flat = " ".join(self.body.split())
        for said in ("Tell the person what it is before you run it: Fly.io's own tool, fetched from Fly.io, or through "
                     "Homebrew on a Mac that has Homebrew",
                     "Then run that line exactly as printed, with a timeout of 10 minutes, and the line above again",
                     "Run no other fly command, and never sign in to Fly.io for them",
                     "What you install yourself is Python and, for a new Chronicle at Fly.io, Fly.io's own tool",
                     "Besides Chronicle, you install two programs without being asked to: Python 3.12 or newer, where "
                     "this computer has none, and Fly.io's own tool, for a new Chronicle at Fly.io.",
                     "Never sign in to Fly.io, and never make, deploy or change anything in their Fly.io account"):
            with self.subTest(said=said):
                self.assertIn(said, flat)

    def test_it_is_written_for_codex_as_well(self):
        """One skill for both clients. Codex gives a skill no placeholder for its own folder, so the skill names its
        tool in words; Codex's sandbox keeps a command to the project and off the network, so the skill asks for what
        setup needs."""
        self.assertIn("connect Codex or Claude Code to it", self.front["description"])
        self.assertIn("Codex has no such placeholder: in Codex, write the full path of the folder\nthis file was read "
                      "from in its place.", self.body)
        self.assertIn("Run the install line with the permissions it needs, outside the sandbox, which Codex asks the "
                      "person to\napprove", self.body)

    def test_from_codex_it_connects_codex_and_asks_about_claude_code(self):
        from_codex = self.body.split("- **In Codex:**")[1].split("\n\n")[0]
        for flag in ("--codex", "--codex-project", "--claude-hooks", "--no-claude"):
            with self.subTest(flag=flag):
                self.assertIn("`" + flag + "`", from_codex)
                self.assertIn(flag, TOOL.read_text(encoding="utf-8"))
        self.assertIn("always add `--codex`", from_codex)
        self.assertIn("If the `claude` command is on this\n  computer, ask", from_codex)
        self.assertIn("**Connect Claude Code later**, from Codex, or after setup left it out: run the update line with "
                      "`--claude-hooks`", self.body)

    def test_the_update_and_setup_again_lines_carry_no_flags(self):
        """Setup keeps the answers about Claude Code and Codex, so the install line with none of them keeps them."""
        bare = '```bash\npython3 "${CLAUDE_SKILL_DIR}/chronicle_setup.py" install\n```'
        update = self.body.split("- **Update it**")[1].split("\n- **")[0]
        self.assertIn(bare.replace("\n", "\n  "), update)
        self.assertNotIn("--", update.replace(bare.replace("\n", "\n  "), ""))
        again = self.body.split("- **Set it up again after a remove**")[1].split("\n- **")[0].split("\n## ")[0]
        self.assertIn("run the update line above", " ".join(again.split()))
        self.assertNotIn("--", again)

    def test_a_missing_python_is_installed_the_way_fly_is(self):
        """Where Python 3.12 or newer is missing, the agent says what it is and the line it will run, runs it, and
        walks the person through what is theirs. The words follow rule 7 of docs/testers.md, but for Linux where no
        Python starts setup: setup says nothing then, so the skill gives its words itself (the test after this one).
        The skill alone is read here, and no test holds the two together."""
        flat = " ".join(self.body.split())
        for said in ("Chronicle needs Python 3.12 or newer, and this computer has none. Say what it is and the line "
                     "you will run, then run it, and walk them through any step that is theirs, such as a password.",
                     "The line is `winget install Python.Python.3.13` on Windows, or `brew install python@3.13` on a "
                     "Mac that has Homebrew.",
                     "Where neither fits on Windows or a Mac, use python.org's installer, one click at a time beside "
                     "them: on Windows they tick the option that adds Python to the PATH, and a Mac asks for its "
                     "password.",
                     "On Linux it needs sudo, so give them what setup would say, to run themselves: install Python "
                     "3.12 or newer with this computer's package manager, or from python.org, and on Ubuntu and Debian "
                     "its venv package with it, such as python3.13-venv.",
                     "Run the install with a timeout of 10 minutes. In Codex it needs the network and writes outside "
                     "the project you are in, so it takes the same permissions as the install line above.",
                     "Then run the line again with the new Python by its full path.",
                     "When it says no Python 3.12 or newer was found, install one the way the point above says: say "
                     "what it is and the line you will run, run it, walk them through any step that is theirs, and "
                     "run setup again with the new Python by its full path. On Linux, give them what setup says, to "
                     "run themselves.",
                     "Do not install anything else unless they ask you to, never run setup with sudo, and never "
                     "install anything with it.",
                     "Two kinds of line are theirs alone: the cloud setup line, under Chronicle in the cloud below, "
                     "and any line that needs sudo, as the one that installs Python on Linux does.",
                     "On Linux the line that installs Python, or a part of it that setup names, needs sudo, so it is "
                     "theirs to run, not yours."):
            with self.subTest(said=said):
                self.assertIn(said, flat)
        for gone in ("when they ask you to", "Do not install Python", "The one exception", "the one program besides",
                     "offer to run setup again once they have", "The one line that is theirs alone"):
            with self.subTest(gone=gone):
                self.assertNotIn(gone, flat)
        for line in ("winget install Python.Python.3.13", "brew install python@3.13"):     # setup's own, too
            self.assertIn(line, TOOL.read_text(encoding="utf-8"))

    def test_where_no_python_starts_setup_the_skill_gives_setups_linux_words_itself(self):
        """With no Python to start it, setup says nothing, so the point for that case cannot send the agent to what
        setup says. On Linux it gives the person setup's own words for a Python too old or missing, to run with sudo
        themselves. Where setup ran and stopped for want of a Python 3.12 or newer, what it said is there to give."""
        bullet = self.body.split("\n- If no Python starts this file at all,")[1].split("\n- ")[0]
        bullet = " ".join(bullet.split())
        self.assertTrue(bullet.startswith("setup cannot say what is missing, so say it yourself:"), bullet)
        self.assertNotIn("what setup says", bullet)
        self.assertIn("On Linux it needs sudo, so give them what setup would say, to run themselves: install Python "
                      "3.12 or newer with this computer's package manager, or from python.org, and on Ubuntu and "
                      "Debian its venv package with it, such as python3.13-venv.", bullet)
        with mock.patch.object(setup_tool, "PLATFORM", "linux"):
            said = " ".join(setup_tool.no_python([]).split())
        self.assertIn("Install one with this computer's package manager, or from python.org. On Ubuntu and Debian, "
                      "install its venv package with it, such as python3.13-venv. Then run setup again.", said)
        for words in ("with this computer's package manager, or from python.org", "Ubuntu and Debian",
                      "its venv package with it, such as python3.13-venv"):
            with self.subTest(words=words):                         # what the skill gives is what setup says
                self.assertIn(words, bullet)
                self.assertIn(words, said)
        stopped = " ".join(self.body.split("\nIf it stops, tell the person")[1].split("\n## ")[0].split())
        self.assertIn("When it says no Python 3.12 or newer was found,", stopped)
        self.assertIn("On Linux, give them what setup says, to run themselves.", stopped)

    def test_nothing_it_runs_agrees_to_terms_for_the_person(self):
        """Agreeing to terms is always the person's own to do. The line that installs Python with winget stays as it
        is, with no flag that agrees for them, and the skill says so in a line of its own: where a line asks them to
        agree, the agent hands it to them to run themselves. Neither the setup tool, the program nor the plugin's hook
        passes such a flag or feeds a command a yes."""
        flat = " ".join(self.body.split())
        self.assertIn("Nothing you run accepts terms or an agreement for the person, by a flag such as winget's "
                      "`--accept-source-agreements` or by answering for them: they do that themselves. If a line you "
                      "run asks them to agree to something, as winget can the first time it runs, do not answer it or "
                      "run it again yourself, whether it waits on the question until the timeout or stops because "
                      "nobody agreed. Give them that line to run in their own terminal, where they read what it asks "
                      "and answer it themselves.", flat)
        hooks = [path for path in sorted((ROOT / "hooks").iterdir()) if path.is_file()]
        code = [TOOL, *sorted((ROOT / "src" / "parsica_chronicle").rglob("*.py")), *hooks]
        texts = {path.relative_to(ROOT).as_posix(): path.read_text(encoding="utf-8") for path in code}
        skill = SKILL.relative_to(ROOT).as_posix()
        texts[skill] = self.body
        self.assertIn("hooks/chronicle-hook.sh", texts)
        lines = {name: re.findall(r"winget install[^`\n\"]*", text) for name, text in texts.items()}
        self.assertEqual(sorted(name for name, found in lines.items() if found),
                         sorted([skill, TOOL.relative_to(ROOT).as_posix()]))
        for name, found in lines.items():
            for line in found:
                with self.subTest(where=name, line=line):
                    self.assertEqual(line.strip(), "winget install Python.Python.3.13")
        yes = r"(?:y|yes)(?:\\r)?(?:\\n)?"    # a yes as it's written in code, with the line's end after it or not
        answering = re.compile(rf"\b(?:echo|printf)\s+{yes}\s*\||[\"']{yes}[\"']\s*\||\byes\s+\|"
                               rf"|\binput\s*=\s*b?[\"']{yes}[\"']", re.I)
        for name, text in texts.items():
            with self.subTest(where=name):
                agreeing = re.findall(r"--(?:accept|agree)[-\w]*", text, re.I)
                self.assertEqual(agreeing, ["--accept-source-agreements"] if name == skill else [])    # named to forbid it
                self.assertEqual(answering.findall(text), [])

    def test_the_plugin_itself_is_removed_one_way(self):
        """In a terminal, with Claude Code's own command, by the plugin's name at its list's name: the skill and
        what remove prints say the same line. docs/connect.md says it too, and is not read here."""
        listed = json.loads((ROOT / ".claude-plugin" / "marketplace.json").read_text(encoding="utf-8"))
        line = f"claude plugin uninstall {PLUGIN['name']}@{listed['name']}"
        self.assertEqual(setup_tool.PLUGIN_REMOVE, line)
        self.assertEqual(listed["plugins"][0]["name"], PLUGIN["name"])
        flat = " ".join(self.body.split())
        self.assertIn(f"The plugin itself is then removed with `{line}`, in a terminal, or in Codex with `/plugins`.",
                      flat)
        for text in (flat, TOOL.read_text(encoding="utf-8")):
            self.assertNotRegex(text, r"with `?/plugin`?[, ]")              # the menu inside a session, no longer

    def test_it_keeps_the_token_and_the_money_out_of_setup(self):
        self.assertIn("Never show, copy, print or ask for the token.", self.body)
        self.assertIn("Never turn on Chronicle's background work during setup", self.body)
        self.assertIn("never run setup with sudo", self.body)
        self.assertIn("Connect Claude Code and Codex through this file only. Do not edit their settings files by hand.",
                      self.body)


if __name__ == "__main__":
    unittest.main()
