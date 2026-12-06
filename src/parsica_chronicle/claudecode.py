"""Claude Code on this computer: Chronicle's hooks in its own settings, for every Claude Code session.

    chronicle claude connect      [--store FOLDER]
    chronicle claude status
    chronicle claude disconnect

The Claude Code plugin brings Chronicle's hooks with it. This is for a computer where Claude Code has no Chronicle
plugin: one set up from Codex, above all, so that a person who sets up from Codex first can set up Claude Code from
there as well. connect writes Chronicle's hooks into Claude Code's own user settings, settings.json in its settings
folder ($CLAUDE_CONFIG_DIR, else .claude in the home folder): the journal as a session starts, a copy of each prompt and
each reply, and the session's end. They are the plugin's hooks (hooks/hooks.json), each running this Python's chronicle
hook in place of the plugin's launcher. Every other setting and every other hook stays as it was. Before connect first
changes the file, it keeps it as it was beside it, as settings.json.before-chronicle, which only its owner can read, as
codex connect does (codex._write); the file is written whole, and only when what is about to be written still reads as
JSON with Chronicle's hooks in it. A settings.json that is a link, as a dotfiles folder makes, is left alone: connect
and disconnect follow no link, change nothing, and say which file it links to (codex.link_problem).

Chronicle's tools are connected apart from this, with claude mcp add (skills/setup/chronicle_setup.py does it, or a
person by hand, as docs/connect.md says): Claude Code keeps a tool server for every project in a state file of its
own, which the claude command writes.

Never twice: when the Claude Code plugin is installed for every project and switched on, its hooks run in every session,
so connect writes none of its own, and takes out those it wrote before. When Claude Code's records cannot be read to
tell, it writes them and says so: two sets of hooks for one start give the session the journal once all the same
(hooks.ONE_OPENING_SECONDS), and each turn is kept once.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shlex
import sys
from pathlib import Path
from typing import Any, Callable

from . import codex, local

PLUGIN = "parsica-chronicle"                        # the Claude Code plugin's name, in .claude-plugin/plugin.json
EVENTS = {"SessionStart": "start", "UserPromptSubmit": "turn", "Stop": "turn", "SessionEnd": "end"}
# As the plugin's hooks/hooks.json has them, which a test holds these to: every way a session starts or starts again,
# a start's time to start the service and wait for the journal, and the turns run in the background.
START_MATCHER = "startup|resume|clear|compact|fork"
TIMEOUTS = {"SessionStart": 30, "UserPromptSubmit": 10, "Stop": 10, "SessionEnd": 10}
IN_BACKGROUND = ("UserPromptSubmit", "Stop")
# A hook connect wrote runs "parsica_chronicle hook", as one command line or as a program and its words.
OURS = re.compile(r"""\bparsica_chronicle['"]?\s+['"]?hook\b""")
WINDOWS = os.name == "nt"                           # whether hooks are written for Windows; tests change it


class ClaudeError(Exception):
    """Claude Code's settings cannot be changed as asked. The message says why; nothing was changed."""


# ---------------------------------------------------------------------- where

def claude_folder(env: dict[str, str] | None = None) -> Path:
    """Claude Code's settings folder: $CLAUDE_CONFIG_DIR, else .claude in the home folder."""
    env = os.environ if env is None else env
    named = (env.get("CLAUDE_CONFIG_DIR") or "").strip()
    return Path(named).expanduser() if named else Path.home() / ".claude"


def plugins_folder(folder: Path, env: dict[str, str] | None = None) -> Path:
    """Where Claude Code keeps its record of the plugins installed: $CLAUDE_CODE_PLUGIN_CACHE_DIR, else plugins in
    its settings folder."""
    env = os.environ if env is None else env
    named = (env.get("CLAUDE_CODE_PLUGIN_CACHE_DIR") or "").strip()
    return Path(named).expanduser() if named else folder / "plugins"


# ---------------------------------------------------------------------- the plugin

def plugin_state(folder: Path, settings: dict[str, Any], env: dict[str, str] | None = None) -> tuple[str, str]:
    """Whether the Claude Code plugin's hooks run in every session, from Claude Code's own records: "on" when it is
    installed for every project (its user scope) and switched on in the user's settings; "off" when it is not;
    "unknown" when the record of installed plugins cannot be read. With the reason, in words. A plugin loaded for
    one session with claude --plugin-dir is recorded nowhere, and counts as not installed."""
    path = plugins_folder(folder, env) / "installed_plugins.json"
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return "off", "not installed"
    except OSError as exc:
        return "unknown", f"{path} cannot be read ({type(exc).__name__})"
    try:
        plugins = json.loads(text).get("plugins")
    except (ValueError, AttributeError):
        plugins = None
    if not isinstance(plugins, dict):
        return "unknown", f"{path} is not laid out as Claude Code's record of its plugins"
    ids = [key for key in plugins if isinstance(key, str) and key.split("@", 1)[0] == PLUGIN]
    if not ids:
        return "off", "not installed"

    def every_project(key: str) -> bool:
        entries = plugins[key] if isinstance(plugins[key], list) else [plugins[key]]
        return any(isinstance(entry, dict) and entry.get("scope", "user") == "user" for entry in entries)

    user = [key for key in ids if every_project(key)]
    if not user:
        return "off", "installed for one project's sessions only"
    enabled = settings.get("enabledPlugins")
    on = [key for key in user if isinstance(enabled, dict) and enabled.get(key) is True]
    if not on:
        return "off", "installed, and switched off"
    return "on", f"installed and switched on ({on[0]})"


# ---------------------------------------------------------------------- settings.json

def _settings(text: str | None, path: Path) -> dict[str, Any]:
    if text is None or not text.strip():
        return {}
    try:
        found = json.loads(text)
    except ValueError as exc:
        raise ClaudeError(f"{path} is not JSON that can be read ({exc}), so nothing was changed") from None
    if not isinstance(found, dict) or not isinstance(found.get("hooks", {}), dict):
        raise ClaudeError(f"{path} is not laid out as Claude Code's settings are, so nothing was changed")
    return found


def _is_ours(handler: Any) -> bool:
    """Whether a hook is one connect wrote: its command, with its words if it has them, runs Chronicle's hook."""
    if not isinstance(handler, dict):
        return False
    words = [str(handler.get("command") or "")] + [str(word) for word in handler.get("args") or []
                                                    if isinstance(handler.get("args"), list)]
    return bool(OURS.search(" ".join(words)))


def _without_ours(groups: Any) -> list[Any]:
    """An event's hook groups, without Chronicle's hooks, and without a group left with none."""
    kept = []
    for group in groups if isinstance(groups, list) else []:
        if isinstance(group, dict) and isinstance(group.get("hooks"), list):
            handlers = [handler for handler in group["hooks"] if not _is_ours(handler)]
            if not handlers and group["hooks"]:
                continue
            group = {**group, "hooks": handlers}
        kept.append(group)
    return kept


def _handler(event: str, store: Path, windows: bool) -> dict[str, Any]:
    """One of Chronicle's hooks. On a Mac or Linux, a command line, which Claude Code gives to sh. On Windows, the
    program and its words apart (Claude Code's exec form), so that no shell reads a path: Claude Code runs a command
    line there through Git Bash, or through PowerShell where Git Bash is not installed, and no one line reads right
    in both."""
    words = [sys.executable, "-m", "parsica_chronicle", "hook", EVENTS[event]]
    if store != Path.home() / local.FOLDER:
        words += ["--store", str(store)]
    handler: dict[str, Any] = {"type": "command"}
    if windows:
        handler.update(command=words[0], args=words[1:])
    else:
        handler["command"] = shlex.join(words)
    handler["timeout"] = TIMEOUTS[event]
    if event in IN_BACKGROUND:
        handler["async"] = True
    return handler


def hooked(settings: dict[str, Any], store: Path, windows: bool | None = None) -> dict[str, Any]:
    """The settings with Chronicle's hooks in them, once each, and every other hook as it was."""
    windows = WINDOWS if windows is None else windows
    after = json.loads(json.dumps(settings))
    hooks = after.setdefault("hooks", {})
    for event in EVENTS:
        group: dict[str, Any] = {"hooks": [_handler(event, store, windows)]}
        if event == "SessionStart":
            group = {"matcher": START_MATCHER, **group}
        hooks[event] = _without_ours(hooks.get(event)) + [group]
    return after


def unhooked(settings: dict[str, Any]) -> tuple[dict[str, Any], bool]:
    """The settings without Chronicle's hooks, and whether any were there. A hooks setting left with nothing in it
    goes too."""
    after = json.loads(json.dumps(settings))
    hooks = after.get("hooks") or {}
    found = False
    for event in list(hooks):
        groups = _without_ours(hooks[event])
        if groups != hooks[event]:
            found = True
        if groups:
            hooks[event] = groups
        else:
            del hooks[event]
    if found and not hooks:
        after.pop("hooks", None)
    return after, found


def ours(settings: dict[str, Any]) -> list[str]:
    """The events Chronicle's hooks are written for in these settings."""
    hooks = settings.get("hooks") or {}
    return [event for event in EVENTS if any(_is_ours(handler) for group in hooks.get(event) or []
                                             if isinstance(group, dict) for handler in group.get("hooks") or [])]


def _others(settings: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    """Everything in the settings but Chronicle's hooks: every other setting, and every other hook by its event."""
    hooks = settings.get("hooks") or {}
    kept = {event: groups for event, groups in ((event, _without_ours(groups)) for event, groups in hooks.items())
            if groups}
    return {key: value for key, value in settings.items() if key != "hooks"}, kept


def _text(settings: dict[str, Any]) -> str:
    return json.dumps(settings, indent=2, ensure_ascii=False) + "\n"


def _write(path: Path, text: str, before: str | None) -> str | None:
    try:
        return codex._write(path, text, before)
    except codex.CodexError as exc:
        raise ClaudeError(str(exc)) from None


def _read(path: Path) -> str | None:
    try:
        return codex._read(path)
    except codex.CodexError as exc:
        raise ClaudeError(str(exc)) from None


def _no_link(path: Path) -> None:
    """Stop before anything is read or written when settings.json is a link, as a dotfiles folder makes
    (codex.link_problem): it is left alone, and what it links to is named, to be changed by hand. Connect run with
    CLAUDE_CONFIG_DIR set to the folder the link points into is no way round it: it
    would look there for Claude Code's record of its plugins, which is not there, and so could write hooks the
    plugin brings already; and it would write a settings.json there, whatever the file the link points to is
    called."""
    problem = codex.link_problem(path)
    if problem is not None:
        raise ClaudeError(f"{problem}. Change that file by hand: docs/connect.md shows Chronicle's hooks, under "
                          "\"Without the plugin\"")


# ---------------------------------------------------------------------- the commands

def connect(folder: Path, store: Path, windows: bool | None = None,
            env: dict[str, str] | None = None) -> tuple[bool, list[str]]:
    """Write Chronicle's hooks into Claude Code's settings, or, when its plugin brings them, take out those connect
    wrote before. Whether the hooks are written there now, and what to tell the person."""
    path = folder / "settings.json"
    _no_link(path)
    before = _read(path)
    settings = _settings(before, path)
    state, why = plugin_state(folder, settings, env)
    notes: list[str] = []
    if state == "on":
        after, found = unhooked(settings)
        notes.append(f"The Claude Code plugin is {why}, and brings Chronicle's hooks to every session, so none were "
                     f"written in {path}" + ("; the ones written there before were taken out" if found else ""))
        if found:
            left = _write(path, _text(after), before)
            if left:
                notes.append(left)
        return False, notes
    if state == "unknown":
        notes.append(f"Whether the Claude Code plugin runs could not be told ({why}), so Chronicle's hooks were "
                     "written all the same. If the plugin runs too, each session still reads the journal once")
    text = _text(hooked(settings, store, windows))
    check = _settings(text, path)
    if ours(check) != list(EVENTS) or _others(check) != _others(settings):
        raise ClaudeError(f"{path} could not be given Chronicle's hooks in a way that reads back, so nothing was "
                          "changed")
    if text != before:
        left = _write(path, text, before)
        if left:
            notes.append(left)
    return True, notes


def _say(label: str, text: str) -> None:
    print(f"  {label:<14}{text}")


def cmd_connect(args: argparse.Namespace) -> int:
    folder = claude_folder()
    written, notes = connect(folder, local.store_folder(args))
    if written:
        print("Claude Code's hooks are connected to Chronicle: every Claude Code session.")
        _say("Hooks", f"the journal at each start, and a copy of each turn, in {folder / 'settings.json'}")
    else:
        print("Claude Code's sessions get Chronicle's hooks from its plugin.")
    kept = folder / ("settings.json" + codex.KEPT)
    if kept.exists():
        _say("Kept", f"{kept}: the file as it was before Chronicle first changed it")
    for note in notes:
        print(note + ".")
    print("Chronicle's tools come apart from these, with claude mcp add. New Claude Code sessions get the journal; "
          "sessions already open, when next started.")
    return 0


def cmd_status(args: argparse.Namespace) -> int:
    folder = claude_folder()
    path = folder / "settings.json"
    settings = _settings(_read(path), path)
    events = ours(settings)
    state, why = plugin_state(folder, settings)
    print(f"Claude Code's settings: {path}")
    _say("Hooks", ", ".join(events) if events else "none of Chronicle's")
    _say("Plugin", why)
    return 0 if state == "on" or len(events) == len(EVENTS) else 1


def cmd_disconnect(args: argparse.Namespace) -> int:
    folder = claude_folder()
    path = folder / "settings.json"
    _no_link(path)
    before = _read(path)
    if before is None:
        print(f"Claude Code: there is no {path}.")
        return 0
    after, found = unhooked(_settings(before, path))
    if not found:
        print(f"Claude Code: {path.name} had no Chronicle hooks.")
        return 0
    left = _write(path, _text(after), before)
    print(f"Claude Code: {path.name}: Chronicle's hooks were taken out.")
    if left:
        print(left + ".")
    return 0


def add_parsers(sub: Any) -> None:
    """chronicle claude ACTION, on the command line's subparsers."""
    claude = sub.add_parser("claude", help="Chronicle's hooks in Claude Code's own settings: connect, status, "
                                           "disconnect",
                            description="Give every Claude Code session on this computer Chronicle's journal, where "
                                        "Claude Code has no Chronicle plugin.")
    actions = claude.add_subparsers(dest="action", required=True)

    def action(name: str, summary: str, func: Callable[[argparse.Namespace], int]) -> argparse.ArgumentParser:
        p = actions.add_parser(name, help=summary, description=summary)
        p.set_defaults(func=func)
        return p

    p = action("connect", "write Chronicle's hooks into Claude Code's settings, unless its plugin brings them",
               cmd_connect)
    p.add_argument("--store", help=f"the store folder; default CHRONICLE_STORE_PATH, else {local.FOLDER} in your "
                                   "home folder")
    action("status", "whether Claude Code's sessions get Chronicle's hooks, and from where", cmd_status)
    action("disconnect", "take Chronicle's hooks out of Claude Code's settings", cmd_disconnect)
