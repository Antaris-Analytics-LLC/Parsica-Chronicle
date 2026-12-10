"""chronicle codex: connecting every Codex session on a computer, or one project's, to the local service.

Codex's settings folders here are temporary folders, and nothing runs Codex. What is checked is what the two files
hold afterwards, read back as TOML and JSON, and that nothing else in them changed.
"""

import io
import json
import os
import shlex
import shutil
import stat
import sys
import tempfile
import tomllib
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

from parsica_chronicle import codex, private
from parsica_chronicle.__main__ import main

from helpers import as_its_folder, make_link, owner_only

OTHER_CONFIG = ('model = "some-model"\n\n[mcp_servers.other]\ncommand = "npx"\nargs = ["-y", "other"]\n\n'
                '[features]\nweb_search = true\n')
OTHER_HOOK = {"type": "command", "command": "notify-me", "timeout": 3}


def hook_words(route, *extra):
    """The command Codex is given for a hook on this computer: the words joined for a POSIX shell, or on Windows a
    PowerShell command with each word in single quotes (the form WindowsTests pins, character by character)."""
    words = [sys.executable, "-m", "parsica_chronicle", "hook", route, "--surface", "codex", *extra]
    if os.name != "nt":
        return shlex.join(words)
    return ('powershell.exe -NoLogo -NoProfile -NonInteractive -Command "& '
            + " ".join("'" + word.replace("'", "''") + "'" for word in words) + '"')


class CodexCase(unittest.TestCase):
    def setUp(self):
        self.home = Path(tempfile.mkdtemp(prefix="chronicle-home-"))
        self.folder = self.home / ".codex"
        patcher = mock.patch.dict(os.environ, {"HOME": str(self.home), "USERPROFILE": str(self.home)})
        patcher.start()
        self.addCleanup(patcher.stop)
        for name in ("CODEX_HOME", "CHRONICLE_STORE_PATH"):
            os.environ.pop(name, None)

    def codex(self, *argv):
        with redirect_stdout(io.StringIO()) as out, mock.patch("sys.stderr", new_callable=io.StringIO) as err:
            code = main(["codex", *argv])
        return code, out.getvalue(), err.getvalue()

    def config(self, folder=None):
        return tomllib.loads(((folder or self.folder) / "config.toml").read_text(encoding="utf-8"))

    def hooks(self, folder=None):
        return json.loads(((folder or self.folder) / "hooks.json").read_text(encoding="utf-8"))["hooks"]

    def ours(self, hooks, event):
        """Chronicle's hooks for one event: told apart here by their words, not by the code being tested."""
        return [handler for group in hooks.get(event, []) for handler in group["hooks"]
                if all(word in handler["command"] for word in ("parsica_chronicle", "hook", "codex"))]

    def write(self, name, text):
        self.folder.mkdir(parents=True, exist_ok=True)
        (self.folder / name).write_text(text, encoding="utf-8")


class ConnectTests(CodexCase):
    def test_a_first_connect_gives_every_session_the_tool_server_and_the_hooks(self):
        code, out, err = self.codex("connect")
        self.assertEqual((code, err), (0, ""))
        config = self.config()
        self.assertEqual(config["mcp_servers"]["chronicle"],
                         {"command": sys.executable, "args": ["-m", "parsica_chronicle", "mcp"]})
        self.assertIs(config["features"]["hooks"], True)
        hooks = self.hooks()
        self.assertEqual(list(hooks), list(codex.EVENTS))
        for event, route in codex.EVENTS.items():
            with self.subTest(event=event):
                [handler] = self.ours(hooks, event)
                self.assertEqual(handler["command"], hook_words(route))
                self.assertEqual(handler["type"], "command")
                # A start may have to start the service and wait for it. Codex holds an interrupt and a session's
                # end to 3 seconds, and warns when given more.
                self.assertEqual(handler["timeout"], {"SessionStart": 30, "UserPromptSubmit": 10, "Stop": 10,
                                                      "Interrupt": 3, "SessionEnd": 3}[event])
                if os.name == "nt":                                 # the same command, under Windows' own key too
                    self.assertEqual(handler["commandWindows"], handler["command"])
                else:
                    self.assertNotIn("commandWindows", handler)
        self.assertEqual(hooks["SessionStart"][0]["matcher"], "^(startup|resume|clear|compact|fork)$")
        self.assertEqual(self.ours(hooks, "SessionStart")[0]["additionalContextLimit"], 30000)
        for name in ("config.toml", "hooks.json"):
            if os.name == "nt":                                         # new: an access list of its own, its owner's
                self.assertTrue(owner_only(self.folder / name))
            else:
                self.assertEqual(stat.S_IMODE((self.folder / name).stat().st_mode), 0o600)   # new: its owner's alone
            self.assertFalse((self.folder / (name + codex.KEPT)).exists())               # nothing was there to keep
        self.assertIn("Codex is connected to Chronicle: every Codex session.", out)
        self.assertIn("Codex says the hooks need review. Trust them, or Chronicle's hooks do not run", out)

    def test_connecting_again_changes_nothing(self):
        self.write("config.toml", OTHER_CONFIG)
        self.codex("connect")
        first = [(self.folder / name).read_bytes() for name in ("config.toml", "hooks.json")]
        for _ in range(2):
            self.codex("connect")
        self.assertEqual([(self.folder / name).read_bytes() for name in ("config.toml", "hooks.json")], first)

    def test_everything_else_in_the_files_stays_and_each_file_is_kept_as_it_was(self):
        self.write("config.toml", OTHER_CONFIG)
        os.chmod(self.folder / "config.toml", 0o644)
        before_hooks = json.dumps({"description": "Mine", "hooks": {"Stop": [{"hooks": [OTHER_HOOK]}]}})
        self.write("hooks.json", before_hooks)
        self.assertEqual(self.codex("connect")[0], 0)
        config = self.config()
        self.assertEqual((config["model"], config["mcp_servers"]["other"], config["features"]["web_search"]),
                         ("some-model", {"command": "npx", "args": ["-y", "other"]}, True))
        hooks = json.loads((self.folder / "hooks.json").read_text(encoding="utf-8"))
        self.assertEqual(hooks["description"], "Mine")
        self.assertEqual(hooks["hooks"]["Stop"][0], {"hooks": [OTHER_HOOK]})               # first, as it was
        self.assertEqual(len(self.ours(hooks["hooks"], "Stop")), 1)
        self.assertEqual((self.folder / ("config.toml" + codex.KEPT)).read_text(encoding="utf-8"), OTHER_CONFIG)
        self.assertEqual((self.folder / ("hooks.json" + codex.KEPT)).read_text(encoding="utf-8"), before_hooks)
        for name in ("config.toml", "hooks.json"):                      # the copies kept: their owner's alone
            self.assertTrue(owner_only(self.folder / (name + codex.KEPT)))
        if os.name == "nt":                                             # as it was: Codex's folder's protection
            self.assertTrue(as_its_folder(self.folder / "config.toml"))
        else:
            self.assertEqual(stat.S_IMODE((self.folder / "config.toml").stat().st_mode), 0o644)   # who could read it
        self.codex("disconnect")
        self.codex("connect")                                             # the first file kept stays the one kept
        self.assertEqual((self.folder / ("config.toml" + codex.KEPT)).read_text(encoding="utf-8"), OTHER_CONFIG)

    def test_a_file_that_only_its_owner_could_read_stays_so(self):
        """A settings file given its own protection keeps it when connect rewrites it: its mode on a Mac or Linux,
        and on Windows its own access list (ReplaceFileW), which a plain move would lose."""
        where = self.folder / "config.toml"
        where.parent.mkdir(parents=True, exist_ok=True)
        if os.name == "nt":
            with os.fdopen(private.create(where), "wb") as out:          # an access list of its own, its owner's
                out.write(OTHER_CONFIG.encode("utf-8"))
        else:
            where.write_text(OTHER_CONFIG, encoding="utf-8")
            os.chmod(where, 0o600)
        self.assertEqual(self.codex("connect")[0], 0)
        self.assertIn("chronicle", self.config()["mcp_servers"])
        self.assertTrue(owner_only(where))
        if os.name != "nt":
            self.assertEqual(stat.S_IMODE(where.stat().st_mode), 0o600)

    def test_hooks_turned_on_already_are_left_and_turned_off_stay_off_and_it_says_so(self):
        self.write("config.toml", "[features]\nhooks = true\n")
        self.assertEqual(self.codex("connect")[0], 0)
        self.assertEqual((self.folder / "config.toml").read_text(encoding="utf-8").count("hooks = true"), 1)
        self.assertIn("chronicle", self.config()["mcp_servers"])
        self.write("config.toml", "[features]\nhooks = false\n")
        code, out, _err = self.codex("connect")
        self.assertEqual(code, 0)
        self.assertIs(self.config()["features"]["hooks"], False)
        self.assertIn("Codex's hooks are turned off in", out)
        self.assertIn("chronicle", self.config()["mcp_servers"])            # the tools are still given

    def test_another_tool_server_named_chronicle_is_left_alone_and_nothing_changes(self):
        text = '[mcp_servers.chronicle]\ncommand = "npx"\nargs = ["-y", "some-other-chronicle"]\n'
        self.write("config.toml", text)
        code, _out, err = self.codex("connect")
        self.assertEqual(code, 2)
        self.assertIn("already has a tool server named chronicle, and it is not Chronicle, so nothing was changed", err)
        self.assertEqual((self.folder / "config.toml").read_text(encoding="utf-8"), text)
        self.assertFalse((self.folder / "hooks.json").exists())             # not half done
        self.assertFalse((self.folder / ("config.toml" + codex.KEPT)).exists())

    def test_an_old_file_windows_still_held_after_its_replace_is_named_and_connect_is_done(self):
        """On Windows, a scan can hold the old config.toml at its backup name past the last try after ReplaceFileW
        worked (private.replace_keeping). The file was written, so connect ends as done, and says which file was
        left beside it, rather than that config.toml could not be written."""
        self.write("config.toml", OTHER_CONFIG)
        self.write("hooks.json", json.dumps({"hooks": {"Stop": [{"hooks": [OTHER_HOOK]}]}}))
        replace_keeping, left = private.replace_keeping, []

        def held_after(where, data, call=None):
            replace_keeping(where, data, call=call)
            if where.name == "config.toml":
                left.append(where.with_name(".~0a1b2c3d"))
                left[0].write_text(OTHER_CONFIG, encoding="utf-8")
                return [left[0]]
            return []

        with mock.patch.object(private, "replace_keeping", held_after):
            code, out, err = self.codex("connect")
        self.assertEqual((code, err), (0, ""))
        self.assertIn(str(left[0]), out)
        self.assertIn("config.toml as it was before", out)
        self.assertEqual(self.config()["mcp_servers"]["chronicle"]["args"][:3], ["-m", "parsica_chronicle", "mcp"])

    def held_once(self, name, how, **others):
        """private.replace_keeping as on Windows when something holds a file: for *name*, *how* is "left" (written,
        the old file left at a backup name), "refused" (not written), or "moved" (not written, and the old file only
        at the backup name, the put-back refused). *others*, by file name with its dot as an underscore, the same for
        other files. Every file not named is written as usual."""
        replace_keeping = private.replace_keeping
        hows = {name: how, **{key.replace("_", "."): value for key, value in others.items()}}

        def held(where, data, call=None):
            how = hows.get(where.name)
            if how is None:
                return replace_keeping(where, data, call=call)
            backup = where.with_name(".~0a1b2c3d" if where.name == "config.toml" else ".~9e8d7c6b")
            if how == "left":
                backup.write_bytes(where.read_bytes())
                replace_keeping(where, data, call=call)
                return [backup]
            error = PermissionError(13, "The process cannot access the file: another process holds it", str(where))
            error.left, error.missing = [], False
            if how == "moved":
                os.replace(where, backup)
                error.left, error.missing = [backup], True
            raise error

        return mock.patch.object(private, "replace_keeping", held)

    def test_disconnect_names_an_old_file_windows_still_held_and_ends_0(self):
        self.write("config.toml", OTHER_CONFIG)
        self.codex("connect")
        with self.held_once("config.toml", "left"):
            code, out, err = self.codex("disconnect")
        self.assertEqual((code, err), (0, ""))
        self.assertIn(f"{self.folder / '.~0a1b2c3d'} is config.toml as it was before this", out)
        self.assertNotIn("chronicle", self.config().get("mcp_servers", {}))

    def test_connect_stopped_by_an_error_names_the_file_it_left_before_it(self):
        """config.toml written with its old file left beside it, then hooks.json refused: connect stops, and says
        both, not hooks.json's error alone."""
        self.write("config.toml", OTHER_CONFIG)
        self.write("hooks.json", json.dumps({"hooks": {}}))
        with self.held_once("config.toml", "left", hooks_json="refused"):
            code, _out, err = self.codex("connect")
        self.assertEqual(code, 2)
        self.assertIn("hooks.json cannot be written: PermissionError", err)
        self.assertIn(f"{self.folder / '.~0a1b2c3d'} is config.toml as it was before this", err)

    def test_connect_stopped_with_config_toml_moved_aside_says_where_it_is(self):
        self.write("config.toml", OTHER_CONFIG)
        with self.held_once("config.toml", "moved"):
            code, _out, err = self.codex("connect")
        self.assertEqual(code, 2)
        self.assertFalse((self.folder / "config.toml").exists())
        moved = self.folder / ".~0a1b2c3d"
        self.assertEqual(moved.read_text(encoding="utf-8"), OTHER_CONFIG)
        self.assertIn(f"config.toml is at {moved}, as it was", err)
        self.assertIn("rename it to config.toml", err)

    def test_connect_stopped_with_nothing_left_says_only_why(self):
        self.write("config.toml", OTHER_CONFIG)
        with self.held_once("config.toml", "refused"):
            code, _out, err = self.codex("connect")
        self.assertEqual(code, 2)
        self.assertEqual(err.strip(), f"chronicle: {self.folder / 'config.toml'} cannot be written: PermissionError")

    def test_an_older_chronicle_tool_server_is_replaced(self):
        for text in ('[mcp_servers.chronicle]\ncommand = "chronicle"\nargs = ["mcp"]\n',
                     '[mcp_servers.chronicle]\ncommand = "/old/program/bin/python"\n'
                     'args = ["-m", "parsica_chronicle", "mcp"]\n\n[mcp_servers.chronicle.env]\nX = "1"\n'
                     '\n[mcp_servers.after]\ncommand = "kept"\n'):
            with self.subTest(text=text):
                self.write("config.toml", text)
                self.assertEqual(self.codex("connect")[0], 0)
                written = (self.folder / "config.toml").read_text(encoding="utf-8")
                self.assertEqual(written.count("[mcp_servers.chronicle"), 1)
                self.assertEqual(self.config()["mcp_servers"]["chronicle"]["command"], sys.executable)
                if "after" in text:
                    self.assertEqual(self.config()["mcp_servers"]["after"], {"command": "kept"})

    def test_settings_that_cannot_be_read_are_not_touched(self):
        for name, text, says in (("config.toml", "this is = = not toml", "is not TOML that can be read"),
                                 ("hooks.json", "{not json", "is not JSON that can be read"),
                                 ("hooks.json", "[1, 2]", "is not laid out as Codex's hooks are")):
            with self.subTest(name=name, text=text):
                for other in ("config.toml", "hooks.json"):
                    (self.folder / other).unlink(missing_ok=True)
                self.write(name, text)
                code, _out, err = self.codex("connect")
                self.assertEqual(code, 2)
                self.assertIn(says, err)
                self.assertEqual((self.folder / name).read_text(encoding="utf-8"), text)
                other = ({"config.toml", "hooks.json"} - {name}).pop()
                self.assertFalse((self.folder / other).exists())        # the other was not written either

    def test_a_tool_server_in_a_form_it_does_not_change_is_said(self):
        self.write("config.toml", 'mcp_servers = { chronicle = { command = "chronicle", args = ["mcp"] } }\n')
        code, _out, err = self.codex("connect")
        self.assertEqual(code, 2)
        self.assertIn("in a form this command does not change", err)

    def test_one_projects_sessions_instead(self):
        project = self.home / "work" / "storefront"
        project.mkdir(parents=True)
        code, out, _err = self.codex("connect", "--project", str(project))
        self.assertEqual(code, 0)
        self.assertIn(f"Codex is connected to Chronicle: sessions in {project}.", out)
        self.assertIn("chronicle", self.config(project / ".codex")["mcp_servers"])
        self.assertEqual(len(self.ours(self.hooks(project / ".codex"), "Stop")), 1)
        self.assertFalse(self.folder.exists())                             # every session's settings untouched
        for wrong, says in (("relative/folder", "must be an absolute path"), (str(self.home / "nowhere"), "is not a folder")):
            with self.subTest(wrong=wrong):
                code, _out, err = self.codex("connect", "--project", wrong)
                self.assertEqual(code, 2)
                self.assertIn(says, err)

    def test_codex_home_is_where_codex_keeps_its_settings(self):
        elsewhere = self.home / "codex-settings"
        with mock.patch.dict(os.environ, {"CODEX_HOME": str(elsewhere)}):
            self.assertEqual(self.codex("connect")[0], 0)
        self.assertIn("chronicle", self.config(elsewhere)["mcp_servers"])
        self.assertFalse(self.folder.exists())

    def test_a_store_folder_named_elsewhere_is_named_in_every_command(self):
        store = self.home / "elsewhere"
        self.codex("connect", "--store", str(store))
        self.assertEqual(self.config()["mcp_servers"]["chronicle"]["args"],
                         ["-m", "parsica_chronicle", "mcp", "--store", str(store)])
        self.assertEqual(self.ours(self.hooks(), "Stop")[0]["command"], hook_words("turn", "--store", str(store)))

    def test_a_store_folder_with_an_emoji_in_its_path_is_named_whole(self):
        """TOML takes a character beyond the basic plane as itself, but not as the two halves JSON escapes it into:
        a store folder with an emoji in its path is connected, and its path reads back whole."""
        for name in ("store \U0001F600", "\U0001D4AEtore"):
            with self.subTest(name=name):
                store = self.home / name
                code, _out, err = self.codex("connect", "--store", str(store))
                self.assertEqual(code, 0, err)
                self.assertEqual(self.config()["mcp_servers"]["chronicle"]["args"],
                                 ["-m", "parsica_chronicle", "mcp", "--store", str(store)])


class BridgeEntryTests(unittest.TestCase):
    """Which tool server in Codex's settings is a Chronicle bridge (codex.is_chronicle): one connect wrote, by any
    Python, or one that runs the chronicle command itself. Its docstring once named an example in docs/connect.md,
    which never showed a hand-written entry for Codex."""

    def test_a_bridge_is_told_by_what_it_runs(self):
        for server, ours in (({"command": sys.executable, "args": ["-m", "parsica_chronicle", "mcp"]}, True),
                             ({"command": "/old/program/bin/python", "args": ["-m", "parsica_chronicle", "mcp",
                                                                              "--store", "/somewhere"]}, True),
                             ({"command": "chronicle", "args": ["mcp"]}, True),
                             ({"command": "C:\\Tools\\Chronicle.EXE", "args": ["mcp"]}, True),
                             ({"command": "chronicle", "args": ["serve"]}, False),
                             ({"command": "npx", "args": ["-y", "some-other-chronicle"]}, False),
                             ({"command": "chronicle"}, False), ("chronicle mcp", False), (None, False)):
            with self.subTest(server=server):
                self.assertIs(codex.is_chronicle(server), ours)

    def test_its_docstring_says_what_it_takes_and_points_at_no_document(self):
        said = " ".join(codex.is_chronicle.__doc__.split())
        self.assertIn("(python -m parsica_chronicle mcp)", said)
        self.assertIn("(chronicle mcp)", said)
        self.assertNotIn("docs/", said)


class TomlStringTests(unittest.TestCase):
    """What connect writes into config.toml as a TOML string: every character as TOML reads it back."""

    def test_every_control_character_reads_back_as_itself(self):
        controls = "".join(chr(code) for code in [*range(0x20), 0x7F])
        for text in (controls, 'a "quoted" path\\with a backslash', "C:\\Users\\Some One\tTab", "\U0001F600 an emoji"):
            with self.subTest(text=text):
                written = codex._toml_string(text)
                self.assertEqual(tomllib.loads("x = " + written)["x"], text)
                self.assertNotRegex(written, "[\x00-\x1f\x7f]")              # each one escaped, none as itself

    def test_half_a_letter_is_refused_and_nothing_is_written(self):
        folder = Path(tempfile.mkdtemp(prefix="chronicle-codex-"))
        with self.assertRaises(codex.CodexError) as raised:
            codex.connect(folder, folder / "store \ud83d")
        self.assertIn("holds a character that is not whole", str(raised.exception))
        self.assertEqual(list(folder.iterdir()), [])


class StatusTests(CodexCase):
    def test_before_and_after(self):
        code, out, _err = self.codex("status")
        self.assertEqual(code, 1)
        self.assertIn("Tool server   not connected", out)
        self.assertIn("Hooks         none of Chronicle's", out)
        self.codex("connect")
        code, out, _err = self.codex("status")
        self.assertEqual(code, 0)
        self.assertIn(f"Tool server   Chronicle, run by {sys.executable}", out)
        self.assertIn("Hooks         SessionStart, UserPromptSubmit, Stop, Interrupt, SessionEnd", out)
        self.assertIn("Hooks on      yes", out)

    def test_another_tool_server_named_chronicle(self):
        self.write("config.toml", '[mcp_servers.chronicle]\ncommand = "npx"\n')
        code, out, _err = self.codex("status")
        self.assertEqual(code, 1)
        self.assertIn("the one named chronicle is not Chronicle", out)


class DisconnectTests(CodexCase):
    def test_it_takes_out_what_connect_put_in_and_leaves_hooks_on(self):
        self.write("config.toml", OTHER_CONFIG)
        self.write("hooks.json", json.dumps({"hooks": {"Stop": [{"hooks": [OTHER_HOOK]}]}}))
        self.codex("connect")
        code, out, _err = self.codex("disconnect")
        self.assertEqual(code, 0)
        self.assertEqual(out, "Codex: config.toml: Chronicle's tool server was taken out. hooks.json: Chronicle's "
                              "hooks were taken out.\n")
        self.assertEqual((self.folder / "config.toml").read_text(encoding="utf-8"),
                         OTHER_CONFIG.replace("[features]\n", "[features]\nhooks = true\n"))
        self.assertEqual(self.hooks(), {"Stop": [{"hooks": [OTHER_HOOK]}]})

    def test_files_connect_made_are_left_with_nothing_of_chronicles(self):
        self.codex("connect")
        self.assertTrue((self.folder / "config.toml").read_text(encoding="utf-8").startswith("[mcp_servers.chronicle]"))
        self.codex("disconnect")
        self.assertEqual(json.loads((self.folder / "hooks.json").read_text(encoding="utf-8")), {"hooks": {}})
        self.assertEqual((self.folder / "config.toml").read_text(encoding="utf-8"), "[features]\nhooks = true\n")

    def test_another_tool_server_named_chronicle_is_left_alone(self):
        text = '[mcp_servers.chronicle]\ncommand = "npx"\n'
        self.write("config.toml", text)
        code, out, _err = self.codex("disconnect")
        self.assertEqual(code, 0)
        self.assertIn("its tool server named chronicle is not Chronicle, so it was left alone", out)
        self.assertEqual((self.folder / "config.toml").read_text(encoding="utf-8"), text)

    def test_with_nothing_there(self):
        code, out, _err = self.codex("disconnect")
        self.assertEqual(code, 0)
        self.assertIn("there is no", out)
        self.assertFalse(self.folder.exists())


class LinkTests(CodexCase):
    """A config.toml or hooks.json that is a link, as a dotfiles folder makes, is left alone, and so is the other
    file: connect and disconnect follow no link, change nothing, and say which file it links to."""

    def test_a_linked_file_is_left_alone_named_and_the_other_file_not_written_either(self):
        dotfiles = Path(tempfile.mkdtemp(prefix="chronicle-dotfiles-"))
        for name, text in (("config.toml", OTHER_CONFIG), ("hooks.json", json.dumps({"hooks": {}}))):
            shutil.rmtree(self.folder, ignore_errors=True)
            self.folder.mkdir()
            target = dotfiles / name
            target.write_text(text, encoding="utf-8")
            link = self.folder / name
            make_link(self, link, target)
            for action in ("connect", "disconnect"):
                with self.subTest(name=name, action=action):
                    code, out, err = self.codex(action)
                    self.assertEqual((code, out), (2, ""))
                    self.assertIn(f"chronicle: {link} is a link to {target}, so it was left alone and nothing was "
                                  "changed: Chronicle follows no link to write a file. Change that file by hand\n",
                                  err)                  # CODEX_HOME would write the other file where Codex never looks
                    self.assertTrue(link.is_symlink())
                    self.assertEqual(target.read_text(encoding="utf-8"), text)
                    self.assertEqual([path.name for path in self.folder.iterdir()], [name])

    def test_both_files_linked_into_one_folder_are_offered_that_folder_and_it_works(self):
        """The one way round a link that works: both files links into one folder, each to a file of its own name.
        Connect names that folder, and run with CODEX_HOME set to it, it writes both files there, which Codex reads
        through the links."""
        dotfiles = Path(tempfile.mkdtemp(prefix="chronicle-dotfiles-"))
        self.folder.mkdir()
        for name, text in (("config.toml", OTHER_CONFIG), ("hooks.json", json.dumps({"hooks": {}}))):
            (dotfiles / name).write_text(text, encoding="utf-8")
            make_link(self, self.folder / name, dotfiles / name)
        for action in ("connect", "disconnect"):
            with self.subTest(action=action):
                code, out, err = self.codex(action)
                self.assertEqual((code, out), (2, ""))
                self.assertIn(f"chronicle: {self.folder / 'config.toml'} is a link to {dotfiles / 'config.toml'}, so "
                              "it was left alone and nothing was changed: Chronicle follows no link to write a file. "
                              f"Change that file by hand, or run chronicle codex {action} again with CODEX_HOME set to "
                              f"{dotfiles}, the folder both config.toml and hooks.json link into\n", err)
        with mock.patch.dict(os.environ, {"CODEX_HOME": str(dotfiles)}):
            code, out, err = self.codex("connect")
        self.assertEqual((code, err), (0, ""))
        self.assertTrue((self.folder / "config.toml").is_symlink() and (self.folder / "hooks.json").is_symlink())
        config = self.config()                                  # read through the links, as Codex reads them
        self.assertEqual((config["model"], sorted(config["mcp_servers"])), ("some-model", ["chronicle", "other"]))
        self.assertEqual(list(self.hooks()), list(codex.EVENTS))

    def test_no_folder_is_offered_where_connect_would_write_a_file_codex_never_reads(self):
        dotfiles = Path(tempfile.mkdtemp(prefix="chronicle-dotfiles-"))
        other = Path(tempfile.mkdtemp(prefix="chronicle-dotfiles-"))
        for how, hooks_to in (("a link to another name", dotfiles / "codex-hooks.json"),
                              ("links into two folders", other / "hooks.json")):
            shutil.rmtree(self.folder, ignore_errors=True)
            self.folder.mkdir()
            for link, target, text in ((self.folder / "config.toml", dotfiles / "config.toml", OTHER_CONFIG),
                                       (self.folder / "hooks.json", hooks_to, json.dumps({"hooks": {}}))):
                target.write_text(text, encoding="utf-8")
                make_link(self, link, target)
            with self.subTest(how=how):
                code, out, err = self.codex("connect")
                self.assertEqual((code, out), (2, ""))
                self.assertTrue(err.endswith(". Change that file by hand\n"), err)

    def test_a_projects_folder_is_never_offered_codex_home(self):
        """CODEX_HOME names Codex's own folder, never a project's: a project's two files linked into one folder are
        left alone and named, to be changed by hand."""
        project = self.home / "storefront"
        (project / ".codex").mkdir(parents=True)
        dotfiles = Path(tempfile.mkdtemp(prefix="chronicle-dotfiles-"))
        for name, text in (("config.toml", OTHER_CONFIG), ("hooks.json", json.dumps({"hooks": {}}))):
            (dotfiles / name).write_text(text, encoding="utf-8")
            make_link(self, project / ".codex" / name, dotfiles / name)
        code, out, err = self.codex("connect", "--project", str(project))
        self.assertEqual((code, out), (2, ""))
        self.assertTrue(err.endswith(". Change that file by hand\n"), err)

    def test_a_projects_linked_file_is_left_alone_too(self):
        project = self.home / "storefront"
        (project / ".codex").mkdir(parents=True)
        target = Path(tempfile.mkdtemp(prefix="chronicle-dotfiles-")) / "hooks.json"
        target.write_text(json.dumps({"hooks": {}}), encoding="utf-8")
        link = project / ".codex" / "hooks.json"
        make_link(self, link, target)
        code, out, err = self.codex("connect", "--project", str(project))
        self.assertEqual((code, out), (2, ""))
        self.assertIn(f"chronicle: {link} is a link to {target}, so it was left alone and nothing was changed: "
                      "Chronicle follows no link to write a file. Change that file by hand\n", err)
        self.assertEqual([path.name for path in (project / ".codex").iterdir()], ["hooks.json"])
        self.assertTrue(link.is_symlink())

    def test_a_target_windows_gives_is_named_as_a_person_types_it(self):
        for given, typed in (("\\\\?\\C:\\dotfiles\\config.toml", "C:\\dotfiles\\config.toml"),
                             ("\\\\?\\UNC\\server\\share\\config.toml", "\\\\server\\share\\config.toml"),
                             ("C:\\dotfiles\\config.toml", "C:\\dotfiles\\config.toml"),
                             ("..\\dotfiles\\config.toml", "..\\dotfiles\\config.toml")):
            with self.subTest(given=given):
                self.assertEqual(codex.as_typed(given), typed)


class WindowsConnectTests(CodexCase):
    """connect, status, connect again and disconnect with the hook commands Windows gets, as they ran on a real
    Windows computer."""

    PYTHON = "C:\\Users\\Some One\\.chronicle\\program\\Scripts\\python.exe"

    def setUp(self):
        super().setUp()
        for target, name, value in ((codex, "WINDOWS", True), (sys, "executable", self.PYTHON)):
            patcher = mock.patch.object(target, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_status_sees_the_hooks_connecting_again_does_not_double_them_and_disconnect_takes_them_out(self):
        self.write("hooks.json", json.dumps({"hooks": {"Stop": [{"hooks": [OTHER_HOOK]}]}}))
        self.assertEqual(self.codex("connect")[0], 0)
        for event in codex.EVENTS:
            [handler] = self.ours(self.hooks(), event)
            self.assertTrue(handler["command"].startswith("powershell.exe "))
            self.assertEqual(handler["commandWindows"], handler["command"])
        code, out, _err = self.codex("status")
        self.assertEqual(code, 0)
        self.assertIn("Hooks         SessionStart, UserPromptSubmit, Stop, Interrupt, SessionEnd", out)
        self.assertEqual(self.codex("connect")[0], 0)
        for event in codex.EVENTS:
            self.assertEqual(len(self.ours(self.hooks(), event)), 1)       # not doubled
        self.assertEqual(self.codex("disconnect")[0], 0)
        self.assertEqual(self.hooks(), {"Stop": [{"hooks": [OTHER_HOOK]}]})   # every one of Chronicle's gone
        self.assertNotIn("chronicle", self.config().get("mcp_servers", {}))
        code, out, _err = self.codex("status")
        self.assertEqual(code, 1)
        self.assertIn("Hooks         none of Chronicle's", out)


class WindowsTests(unittest.TestCase):
    PYTHON = "C:\\Users\\Some O'Neil\\.chronicle\\program\\Scripts\\python.exe"

    def test_a_hook_runs_through_powershell_with_each_word_quoted(self):
        with mock.patch.object(sys, "executable", self.PYTHON):
            command = codex.hook_command("turn", Path.home() / ".chronicle", windows=True)
        self.assertEqual(command, "powershell.exe -NoLogo -NoProfile -NonInteractive -Command \"& "
                                  "'C:\\Users\\Some O''Neil\\.chronicle\\program\\Scripts\\python.exe' '-m' "
                                  "'parsica_chronicle' 'hook' 'turn' '--surface' 'codex'\"")

    def test_a_path_a_windows_hook_cannot_carry_is_refused(self):
        for mark in ("%", "!", '"'):
            with self.subTest(mark=mark), mock.patch.object(sys, "executable", "C:\\a" + mark + "b\\python.exe"):
                with self.assertRaises(codex.CodexError):
                    codex.hook_command("turn", Path.home() / ".chronicle", windows=True)

    def test_chronicles_hooks_are_known_in_either_form_and_nothing_else_is(self):
        store = Path.home() / ".chronicle"
        posix, windows = (codex.hook_command("turn", store, windows=flag) for flag in (False, True))
        self.assertIn("'parsica_chronicle' 'hook'", windows)              # Windows quotes each word on its own
        for handler in ({"command": posix}, {"command": windows}, {"command": "other", "commandWindows": windows}):
            self.assertTrue(codex._is_ours(handler), handler)
        for command in ("chronicle hook turn --surface codex",            # a person's own, written by hand
                        "notify-me", "python -m parsica_chronicle hooks", "python -m parsica_chronicle mcp"):
            self.assertFalse(codex._is_ours({"command": command}), command)

    def test_each_hook_says_its_command_for_windows_too(self):
        text = codex.hooked(None, Path("hooks.json"), Path.home() / ".chronicle", windows=True)
        for event, groups in json.loads(text)["hooks"].items():
            [handler] = groups[0]["hooks"]
            self.assertEqual(handler["commandWindows"], handler["command"])
            self.assertTrue(handler["command"].startswith("powershell.exe "))


if __name__ == "__main__":
    unittest.main()
