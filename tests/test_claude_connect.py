"""chronicle claude: Chronicle's hooks in Claude Code's own settings, for a computer where Claude Code has no
Chronicle plugin, and none when its plugin brings them.

Claude Code's settings folders here are temporary folders, and nothing runs Claude Code. What is checked is what
settings.json holds afterwards, read back as JSON, and that nothing else in it changed.
"""

import io
import json
import os
import shlex
import stat
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

from parsica_chronicle import claudecode, codex
from parsica_chronicle.__main__ import main

from helpers import make_link, owner_only

ROOT = Path(__file__).resolve().parent.parent
OTHER_HOOK = {"type": "command", "command": "notify-me", "timeout": 3}
OTHER = {"model": "some-model", "permissions": {"allow": ["Bash(ls:*)"]},
         "hooks": {"Stop": [{"hooks": [OTHER_HOOK]}], "PreToolUse": [{"matcher": "Bash", "hooks": [OTHER_HOOK]}]}}


class ClaudeCase(unittest.TestCase):
    def setUp(self):
        self.home = Path(tempfile.mkdtemp(prefix="chronicle-home-"))
        self.folder = self.home / ".claude"
        patcher = mock.patch.dict(os.environ, {"HOME": str(self.home), "USERPROFILE": str(self.home)})
        patcher.start()
        self.addCleanup(patcher.stop)
        for name in ("CLAUDE_CONFIG_DIR", "CLAUDE_CODE_PLUGIN_CACHE_DIR", "CHRONICLE_STORE_PATH"):
            os.environ.pop(name, None)
        windows = mock.patch.object(claudecode, "WINDOWS", False)
        windows.start()
        self.addCleanup(windows.stop)

    def claude(self, *argv):
        with redirect_stdout(io.StringIO()) as out, mock.patch("sys.stderr", new_callable=io.StringIO) as err:
            code = main(["claude", *argv])
        return code, out.getvalue(), err.getvalue()

    def settings(self, folder=None):
        return json.loads(((folder or self.folder) / "settings.json").read_text(encoding="utf-8"))

    def write(self, value, name="settings.json", folder=None):
        folder = folder or self.folder
        folder.mkdir(parents=True, exist_ok=True)
        (folder / name).write_text(value if isinstance(value, str) else json.dumps(value), encoding="utf-8")

    def ours(self, hooks, event):
        """Chronicle's hooks for one event: told apart here by their words, not by the code being tested."""
        return [handler for group in hooks.get(event, []) for handler in group["hooks"]
                if "parsica_chronicle" in handler["command"] + " ".join(handler.get("args", []))]

    def installed(self, scope="user", enabled=True, name="parsica-chronicle@parsica", folder=None):
        """Claude Code's own record of the plugin, as it keeps it: installed_plugins.json, and the switch in the
        user's settings."""
        record = {"version": 2, "plugins": {name: [{"scope": scope, "installPath": "/somewhere", "version": "1.0.0"}]}}
        self.write(record, "installed_plugins.json", (folder or self.folder) / "plugins")
        settings = self.settings() if (self.folder / "settings.json").exists() else {}
        settings["enabledPlugins"] = {name: enabled}
        self.write(settings)


class ConnectTests(ClaudeCase):
    def test_a_first_connect_gives_every_session_the_plugins_hooks_run_by_this_program(self):
        code, out, _err = self.claude("connect")
        self.assertEqual(code, 0)
        self.assertIn("every Claude Code session", out)
        hooks = self.settings()["hooks"]
        self.assertEqual(list(hooks), list(claudecode.EVENTS))
        for event, route in claudecode.EVENTS.items():
            with self.subTest(event=event):
                [handler] = self.ours(hooks, event)
                self.assertEqual(handler["command"], shlex.join([sys.executable, "-m", "parsica_chronicle", "hook",
                                                                 route]))
        self.assertEqual(hooks["SessionStart"][0]["matcher"], "startup|resume|clear|compact|fork")
        self.assertTrue(owner_only(self.folder / "settings.json"))
        self.assertFalse((self.folder / ("settings.json" + codex.KEPT)).exists())     # nothing was there to keep

    def test_the_hooks_are_the_plugins_own_event_by_event(self):
        """The same events, matchers, time limits and background turns as the plugin's hooks/hooks.json: a session
        gets the same from either."""
        self.claude("connect")
        written = self.settings()["hooks"]
        plugin = json.loads((ROOT / "hooks" / "hooks.json").read_text(encoding="utf-8"))["hooks"]
        self.assertEqual(list(written), list(plugin))

        def shape(groups):
            return [({k: v for k, v in group.items() if k != "hooks"},
                     [{k: v for k, v in hook.items() if k not in ("command", "args")} for hook in group["hooks"]])
                    for group in groups]

        for event in plugin:
            with self.subTest(event=event):
                self.assertEqual(shape(written[event]), shape(plugin[event]))

    def test_connecting_again_changes_nothing(self):
        self.write(OTHER)
        self.claude("connect")
        first = (self.folder / "settings.json").read_bytes()
        for _ in range(2):
            self.claude("connect")
        self.assertEqual((self.folder / "settings.json").read_bytes(), first)

    def test_everything_else_stays_and_the_file_is_kept_as_it_was(self):
        self.write(OTHER)
        os.chmod(self.folder / "settings.json", 0o644)
        before = (self.folder / "settings.json").read_text(encoding="utf-8")
        self.assertEqual(self.claude("connect")[0], 0)
        settings = self.settings()
        self.assertEqual((settings["model"], settings["permissions"]), (OTHER["model"], OTHER["permissions"]))
        self.assertEqual(settings["hooks"]["PreToolUse"], OTHER["hooks"]["PreToolUse"])
        self.assertEqual(settings["hooks"]["Stop"][0], {"hooks": [OTHER_HOOK]})          # first, as it was
        self.assertEqual(len(self.ours(settings["hooks"], "Stop")), 1)
        kept = self.folder / ("settings.json" + codex.KEPT)
        self.assertEqual(kept.read_text(encoding="utf-8"), before)
        self.assertTrue(owner_only(kept))
        if os.name != "nt":
            self.assertEqual(stat.S_IMODE((self.folder / "settings.json").stat().st_mode), 0o644)   # who could read it

    def test_with_the_plugin_installed_and_on_none_are_written_and_earlier_ones_come_out(self):
        self.write(OTHER)
        self.claude("connect")
        self.installed()
        code, out, _err = self.claude("connect")
        self.assertEqual(code, 0)
        self.assertIn("from its plugin", out)
        self.assertIn("the ones written there before were taken out", out)
        settings = self.settings()
        self.assertEqual(settings["hooks"], OTHER["hooks"])
        self.assertEqual(settings["enabledPlugins"], {"parsica-chronicle@parsica": True})
        code, out, _err = self.claude("connect")                         # again: nothing to take out
        self.assertNotIn("taken out", out)
        self.assertEqual(self.settings()["hooks"], OTHER["hooks"])

    def test_a_plugin_switched_off_for_one_project_or_from_another_name_leaves_the_hooks_written(self):
        for kind, record in (("switched off", {"enabled": False}), ("one project's", {"scope": "project"}),
                             ("another plugin", {"name": "something-else@parsica"})):
            with self.subTest(kind=kind):
                (self.folder / "settings.json").unlink(missing_ok=True)
                self.installed(**record)
                self.assertEqual(self.claude("connect")[0], 0)
                self.assertEqual([event for event in claudecode.EVENTS if self.ours(self.settings()["hooks"], event)],
                                 list(claudecode.EVENTS))

    def test_a_record_that_cannot_be_read_writes_them_and_says_so(self):
        self.write("{not json", "installed_plugins.json", self.folder / "plugins")
        code, out, _err = self.claude("connect")
        self.assertEqual(code, 0)
        self.assertIn("could not be told", out)
        self.assertIn("reads the journal once", out)
        self.assertEqual(len(self.ours(self.settings()["hooks"], "SessionStart")), 1)

    def test_settings_that_cannot_be_read_are_not_touched(self):
        for text in ("{not json", "[1, 2]", '{"hooks": "nope"}'):
            with self.subTest(text=text):
                self.write(text)
                code, _out, err = self.claude("connect")
                self.assertEqual(code, 2)
                self.assertIn("nothing was changed", err)
                self.assertEqual((self.folder / "settings.json").read_text(encoding="utf-8"), text)
                self.assertFalse((self.folder / ("settings.json" + codex.KEPT)).exists())

    def test_claude_config_dir_and_the_plugin_records_own_folder_are_where_they_say(self):
        elsewhere, records = self.home / "claude-work", self.home / "plugin-records"
        with mock.patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": str(elsewhere),
                                          "CLAUDE_CODE_PLUGIN_CACHE_DIR": str(records)}):
            self.claude("connect")
            self.assertEqual(len(self.ours(self.settings(elsewhere)["hooks"], "SessionEnd")), 1)
            self.write({"plugins": {"parsica-chronicle@parsica": [{"scope": "user"}]}}, "installed_plugins.json",
                       records)
            settings = self.settings(elsewhere)
            settings["enabledPlugins"] = {"parsica-chronicle@parsica": True}
            self.write(settings, folder=elsewhere)
            self.assertIn("from its plugin", self.claude("connect")[1])
            self.assertNotIn("hooks", self.settings(elsewhere))
        self.assertFalse(self.folder.exists())

    def test_a_store_folder_named_elsewhere_is_named_in_every_hook(self):
        store = self.home / "my store"
        self.claude("connect", "--store", str(store))
        for event in claudecode.EVENTS:
            with self.subTest(event=event):
                [handler] = self.ours(self.settings()["hooks"], event)
                self.assertEqual(shlex.split(handler["command"])[-2:], ["--store", str(store)])


class StatusTests(ClaudeCase):
    def test_before_and_after_and_with_the_plugin(self):
        code, out, _err = self.claude("status")
        self.assertEqual(code, 1)
        self.assertIn("none of Chronicle's", out)
        self.assertIn("not installed", out)
        self.claude("connect")
        code, out, _err = self.claude("status")
        self.assertEqual(code, 0)
        self.assertIn("SessionStart, UserPromptSubmit, Stop, SessionEnd", out)
        self.installed()
        self.claude("connect")
        code, out, _err = self.claude("status")
        self.assertEqual(code, 0)
        self.assertIn("installed and switched on (parsica-chronicle@parsica)", out)


class DisconnectTests(ClaudeCase):
    def test_it_takes_out_what_connect_put_in_and_nothing_else(self):
        self.write(OTHER)
        self.claude("connect")
        code, out, _err = self.claude("disconnect")
        self.assertEqual(code, 0)
        self.assertIn("Chronicle's hooks were taken out", out)
        settings = self.settings()
        self.assertEqual(settings["hooks"], OTHER["hooks"])
        self.assertEqual((settings["model"], settings["permissions"]), (OTHER["model"], OTHER["permissions"]))

    def test_a_file_connect_made_is_left_with_no_hooks_setting(self):
        self.claude("connect")
        self.claude("disconnect")
        self.assertEqual(self.settings(), {})

    def test_with_nothing_there(self):
        there = self.folder / "settings.json"
        self.assertEqual(self.claude("disconnect")[:2], (0, f"Claude Code: there is no {there}.\n"))
        self.write(OTHER)
        self.assertEqual(self.claude("disconnect")[:2], (0, "Claude Code: settings.json had no Chronicle hooks.\n"))
        self.assertEqual(self.settings(), OTHER)


class LinkTests(ClaudeCase):
    """A settings.json that is a link, as a dotfiles folder makes, is left alone: connect and disconnect follow no
    link, change nothing, and say which file it links to."""

    def test_a_linked_settings_file_is_left_alone_and_what_it_links_to_is_named(self):
        dotfiles = Path(tempfile.mkdtemp(prefix="chronicle-dotfiles-"))
        target = dotfiles / "settings.json"
        link = self.folder / "settings.json"
        self.folder.mkdir()
        for how, points_to, named in (("absolute", target, target),
                                      ("relative", Path("..") / ".." / dotfiles.name / "settings.json",
                                       self.folder / ".." / ".." / dotfiles.name / "settings.json"),
                                      ("to nothing", dotfiles / "gone.json", dotfiles / "gone.json")):
            target.write_text(json.dumps(OTHER), encoding="utf-8")
            link.unlink(missing_ok=True)                        # the link, or a file put in its place
            make_link(self, link, points_to)
            if how == "relative" and dotfiles.parent != self.home.parent:
                continue                                        # the two temporary folders are not side by side
            made = os.readlink(link)                            # as this system gives it: on Windows with \\?\ in front
            for action in ("connect", "disconnect"):
                with self.subTest(how=how, action=action):
                    code, out, err = self.claude(action)
                    self.assertEqual((code, out), (2, ""))
                    self.assertIn(f"chronicle: {link} is a link to {named}, so it was left alone and nothing was "
                                  "changed: Chronicle follows no link to write a file. Change that file by hand: "
                                  "docs/connect.md shows Chronicle's hooks, under \"Without the plugin\"\n", err)
                    self.assertNotIn("CLAUDE_CONFIG_DIR", err)          # no way round it: see claudecode._no_link
                    self.assertTrue(link.is_symlink())
                    self.assertEqual(os.readlink(link), made)
                    self.assertEqual(json.loads(target.read_text(encoding="utf-8")), OTHER)
                    self.assertEqual(sorted(path.name for path in dotfiles.iterdir()), ["settings.json"])
                    self.assertEqual(sorted(path.name for path in self.folder.iterdir()), ["settings.json"])


class WindowsTests(ClaudeCase):
    """On Windows Claude Code runs a hook's command line through Git Bash, or through PowerShell where Git Bash is
    not installed. Chronicle's hooks are written as a program and its words instead (Claude Code's exec form), so
    that no shell reads a path, whichever it is."""

    def setUp(self):
        super().setUp()
        windows = mock.patch.object(claudecode, "WINDOWS", True)
        windows.start()
        self.addCleanup(windows.stop)

    def test_each_hook_is_the_program_and_its_words(self):
        store = self.home / "it's 100% mine"
        self.claude("connect", "--store", str(store))
        for event, route in claudecode.EVENTS.items():
            with self.subTest(event=event):
                [handler] = self.ours(self.settings()["hooks"], event)
                self.assertEqual((handler["command"], handler["args"]),
                                 (sys.executable, ["-m", "parsica_chronicle", "hook", route, "--store", str(store)]))

    def test_status_sees_them_connecting_again_does_not_double_them_and_disconnect_takes_them_out(self):
        self.write(OTHER)
        self.claude("connect")
        self.claude("connect")
        self.assertEqual(self.claude("status")[0], 0)
        self.assertEqual(len(self.ours(self.settings()["hooks"], "Stop")), 1)
        self.claude("disconnect")
        self.assertEqual(self.settings()["hooks"], OTHER["hooks"])

    def test_chronicles_hooks_are_known_in_either_form_and_nothing_else_is(self):
        for handler, mine in (({"command": "python -m parsica_chronicle hook start"}, True),
                              ({"command": "C:\\p\\python.exe",
                                "args": ["-m", "parsica_chronicle", "hook", "end"]}, True),
                              ({"command": "chronicle hook start"}, False),          # written by hand: the person's
                              ({"command": "notify-me", "args": ["parsica_chronicle"]}, False),
                              ({"command": "x", "args": "not a list"}, False), ("not a hook", False)):
            with self.subTest(handler=handler):
                self.assertEqual(claudecode._is_ours(handler), mine)


if __name__ == "__main__":
    unittest.main()
