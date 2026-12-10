"""Codex on this computer: connect every Codex session to the local service (local.py), or one project's sessions.

    chronicle codex connect      [--project FOLDER] [--store FOLDER]
    chronicle codex status       [--project FOLDER]
    chronicle codex disconnect   [--project FOLDER]

connect writes two files in Codex's own settings folder ($CODEX_HOME, else .codex in the home folder), or with
--project in that project's .codex folder:

- config.toml: Chronicle's tool server, [mcp_servers.chronicle], which Codex starts as this Python running the
  bridge (chronicle mcp, bridge.py); and [features] hooks = true, which turns Codex's hooks on.
- hooks.json: Chronicle's hooks. A session start gets the journal; each prompt and each reply is kept as a
  conversation copy; an interrupted turn and the session's end are recorded. Each runs this Python's
  chronicle hook --surface codex.

Nothing else in either file changes. A tool server named chronicle that is not Chronicle is left alone, and connect
stops and says so; every other server and every other hook stays as it was. Before connect first changes a file, it
keeps the file as it was beside it, as <name>.before-chronicle. Each file is written whole, and only when what is
about to be written still reads as TOML or JSON with Chronicle's entries in it. disconnect takes out what connect
put in and leaves [features] as it is, since other hooks may need it. A file that is a link, as a dotfiles folder
makes, is left alone, and so is the other one: connect and disconnect follow no link, change nothing, and say which
file it links to (link_problem).

Not yet run against Codex itself: the files, the events and their fields are as an earlier Codex integration used
them.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shlex
import sys
import tomllib
from pathlib import Path
from typing import Any, Callable

from . import local, private
from .extras import program

SERVER = "chronicle"
EVENTS = {"SessionStart": "start", "UserPromptSubmit": "turn", "Stop": "turn", "Interrupt": "turn",
          "SessionEnd": "end"}
# Seconds each hook may take. A start may have to start the service and wait for it. Codex holds an interrupt and a
# session's end to 3 seconds at most, and warns when given more.
TIMEOUTS = {"SessionStart": 30, "UserPromptSubmit": 10, "Stop": 10, "Interrupt": 3, "SessionEnd": 3}
START_MATCHER = "^(startup|resume|clear|compact|fork)$"     # every way a Codex session starts or starts again
CONTEXT_LIMIT = 30000                                # the most of a start's answer Codex is to show the session
KEPT = ".before-chronicle"                          # the suffix of a file as it was before connect changed it
# Every hook connect writes runs "parsica_chronicle hook": on Windows as words quoted one by one ('parsica_chronicle'
# 'hook'), so the two words are looked for with or without quotes around them.
OURS = re.compile(r"""\bparsica_chronicle['"]?\s+['"]?hook\b""")
WINDOWS = os.name == "nt"                           # whether hook commands are written for Windows; tests change it
DESCRIPTION = "Parsica Chronicle: the journal as a session starts, and a copy of each turn."


class CodexError(Exception):
    """Codex cannot be connected or disconnected as asked. The message says why; nothing was changed."""


# ---------------------------------------------------------------------- where

def codex_folder(project: str | None, env: dict[str, str] | None = None) -> Path:
    """Codex's settings folder: a project's .codex with *project*, else $CODEX_HOME, else .codex at home."""
    env = os.environ if env is None else env
    if project:
        folder = Path(project).expanduser()
        if not folder.is_absolute():
            raise CodexError(f"the project folder must be an absolute path, got {project!r}")
        if not folder.is_dir():
            raise CodexError(f"{folder} is not a folder")
        return folder / ".codex"
    named = (env.get("CODEX_HOME") or "").strip()
    return Path(named).expanduser() if named else Path.home() / ".codex"


def _store_words(store: Path) -> list[str]:
    return [] if store == Path.home() / local.FOLDER else ["--store", str(store)]


def bridge_argv(store: Path) -> list[str]:
    """The tool server's command: this Python running the bridge."""
    return [sys.executable, "-m", "parsica_chronicle", "mcp", *_store_words(store)]


def hook_command(route: str, store: Path, windows: bool | None = None) -> str:
    """One hook's command line: this Python running chronicle hook for Codex. On Windows, as a PowerShell command,
    with each word in single quotes, so that nothing in a path is read as more than a word."""
    words = [sys.executable, "-m", "parsica_chronicle", "hook", route, "--surface", "codex", *_store_words(store)]
    if not (WINDOWS if windows is None else windows):
        return shlex.join(words)
    if any(any(mark in word for mark in '%!\r\n"') for word in words):
        raise CodexError("a path here holds %, !, a quote or a line break, which a Windows hook command cannot carry")
    inner = "& " + " ".join("'" + word.replace("'", "''") + "'" for word in words)
    return 'powershell.exe -NoLogo -NoProfile -NonInteractive -Command "' + inner + '"'


def is_chronicle(server: Any) -> bool:
    """Whether a tool server in Codex's settings is a Chronicle bridge: one connect wrote, with this program folder's
    Python or an older one's (python -m parsica_chronicle mcp), or one that runs the chronicle command itself
    (chronicle mcp), as a person may have written by hand."""
    if not isinstance(server, dict):
        return False
    command = str(server.get("command", ""))
    args = [str(word) for word in server.get("args") or []]
    name = command.replace("\\", "/").rsplit("/", 1)[-1].lower()
    return args[:3] == ["-m", "parsica_chronicle", "mcp"] or (name in ("chronicle", "chronicle.exe")
                                                               and args[:1] == ["mcp"])


# ---------------------------------------------------------------------- reading and writing a file whole

def _read(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise CodexError(f"{path} cannot be read: {type(exc).__name__}") from None


def link_problem(path: Path) -> str | None:
    """What to say of *path* when it is a link, as a dotfiles folder makes, or None when it is not. Writing it whole
    would put a plain file where the link is, and the file it links to would never get what was written, so it is
    left alone and nothing is changed. The link is not followed: what it links to is named, as the link says it, so that
    the person can change that file or point the command at it."""
    if not path.is_symlink():
        return None
    target = linked_to(path)
    named = "a link" if target is None else f"a link to {target}"
    return f"{path} is {named}, so it was left alone and nothing was changed: Chronicle follows no link to write a file"


def linked_to(path: Path) -> Path | None:
    """What the link *path* points to, as the link says it, put after its own folder when it says it from there; None
    when *path* is not a link or the link cannot be read. Nothing is followed."""
    if not path.is_symlink():
        return None
    try:
        written = os.readlink(path)
    except OSError:
        return None
    target = Path(as_typed(written) if os.name == "nt" else written)
    return target if target.is_absolute() else path.parent / target


def as_typed(target: str) -> str:
    r"""A link's target on Windows as a person types it. Windows hands a full one back with \\?\ in front, the mark
    that lets a path run past 260 letters (os.readlink), and \\?\UNC\ for a shared folder's \\, which nobody
    types and nobody would know to look for."""
    if target.startswith("\\\\?\\UNC\\"):
        return "\\\\" + target[len("\\\\?\\UNC\\"):]
    if target.startswith("\\\\?\\"):
        return target[len("\\\\?\\"):]
    return target


def _no_link(folder: Path, action: str) -> None:
    """Stop before anything is read or written when config.toml or hooks.json in *folder* is a link (link_problem):
    neither file is written then. Codex's own folder is told the way round it only where it works: both files links
    to files of their own names in one folder. Connect run with CODEX_HOME set to that folder writes both there, and
    Codex reads them through the links. With one file a link alone, or a link to a file of another name, connect
    would write a file there that Codex never reads, so it is not offered."""
    paths = (folder / "config.toml", folder / "hooks.json")
    for path in paths:
        problem = link_problem(path)
        if problem is not None:
            hint = "Change that file by hand"
            there = links_into_one_folder(paths) if folder == codex_folder(None) else None
            if there is not None:
                hint += (f", or run {program()} codex {action} again with CODEX_HOME set to {there}, the folder both "
                         "config.toml and hooks.json link into")
            raise CodexError(f"{problem}. {hint}")


def links_into_one_folder(paths: tuple[Path, ...]) -> Path | None:
    """The one folder that every file of *paths* is a link into, each to a file of its own name, or None. Told from
    the links alone, as they say it: nothing is followed."""
    folders: list[Path] = []
    for path in paths:
        target = linked_to(path)
        if target is None or os.path.normcase(target.name) != os.path.normcase(path.name):
            return None
        folders.append(Path(os.path.normpath(target.parent)))
    one = {os.path.normcase(str(folder)) for folder in folders}
    return folders[0] if folders and len(one) == 1 else None


def _write(path: Path, text: str, before: str | None) -> str | None:
    """Write *path* whole. The first time Chronicle changes a file that was there, the file as it was is kept
    beside it, readable by its owner alone. A new file can be read by its owner alone, on every system
    (private.replace); one that was there keeps who could read it, its mode on a Mac or Linux and its own access list
    on Windows (private.replace_keeping). Lines end as this computer ends them, as they always did.

    Returns what to tell the person when the file was written and something was left beside it: on Windows, the old
    file at the name it was moved to while the new one took its place, still held by another program past the last
    try to take it away (private.replace_keeping). Else None. When it cannot be written, the error says what was
    left beside it too (_cannot_write), and where the file as it was is, when Windows moved it aside and would not
    move it back."""
    kept = path.with_name(path.name + KEPT)
    data = text.replace("\n", os.linesep).encode("utf-8")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        if before is not None and not kept.exists():
            try:
                with os.fdopen(private.create(kept), "wb") as out:
                    out.write(before.replace("\n", os.linesep).encode("utf-8"))
            except FileExistsError:
                pass                                        # kept a moment ago: the first one kept stays the one
        if before is None:
            private.replace(path, data)
            return None
        left = private.replace_keeping(path, data)
    except OSError as exc:
        raise CodexError(_cannot_write(path, exc)) from None
    if not left:
        return None
    return (f"{_names(left)} {'is' if len(left) == 1 else 'are'} {path.name} as it was before this, which another "
            f"program still held once the new one was in place, so {_it(left)} left there. "
            f"{_it(left, 'It', 'They')} can be deleted")


def _names(paths: list[Path]) -> str:
    return " and ".join(str(path) for path in paths)


def _it(paths: list[Path], one: str = "it was", more: str = "they were") -> str:
    return one if len(paths) == 1 else more


def _cannot_write(path: Path, exc: OSError) -> str:
    """Why *path* could not be written, and what the try left beside it (private.replace_keeping): never a file
    left unsaid, the file as it was above all, when Windows moved it aside and would not move it back."""
    said = f"{path} cannot be written: {type(exc).__name__}"
    left = list(getattr(exc, "left", None) or [])
    if getattr(exc, "missing", False) and left:
        moved = left.pop()
        said += (f". Windows moved it aside to put the new one in its place, and would not move it back: {path.name} "
                 f"is at {moved}, as it was. To have it back, rename it to {path.name}")
    if left:
        said += (f". {_names(left)}, which Windows left beside it while trying, {_it(left, 'is', 'are')} not needed "
                 f"and can be deleted")
    return said


# ---------------------------------------------------------------------- config.toml

_SERVER_HEADER = re.compile(r'^\s*\[\s*mcp_servers\s*\.\s*("chronicle"|chronicle)\s*(\.[^\]]*)?\]\s*(#.*)?$')
_FEATURES_HEADER = re.compile(r"^\s*\[\s*features\s*\]\s*(#.*)?$")
_ANY_HEADER = re.compile(r"^\s*\[")


def _toml(text: str, path: Path) -> dict[str, Any]:
    try:
        return tomllib.loads(text)
    except tomllib.TOMLDecodeError as exc:
        raise CodexError(f"{path} is not TOML that can be read ({exc}), so nothing was changed") from None


def _without_server(text: str) -> str:
    """The TOML text without its [mcp_servers.chronicle] table, and any of that table's own tables."""
    kept: list[str] = []
    inside = False
    for line in text.splitlines(keepends=True):
        if _SERVER_HEADER.match(line):
            inside = True
            continue
        if inside and _ANY_HEADER.match(line):
            inside = False
        if not inside:
            kept.append(line)
    return "".join(kept)


def _ending(text: str) -> str:
    """The text with one line break at its end and no empty lines after it: what is added after it then sits the
    same way every time, so that connecting again changes nothing."""
    return text.rstrip("\n") + "\n" if text.strip() else ""


def _append(text: str, block: str) -> str:
    """*block* after *text*, set off by one empty line, or alone at the top of a file that held nothing."""
    return _ending(text) + block if text.strip() else block.lstrip("\n")


def _toml_string(text: str) -> str:
    """*text* as a TOML basic string: the quote, the backslash and the control characters escaped, as TOML has them,
    and every other character as itself. Not json.dumps, which writes a character beyond the basic plane, an emoji
    in a path among them, as the two halves of a UTF-16 pair, and TOML refuses those as not characters at all."""
    if any(0xD800 <= ord(ch) <= 0xDFFF for ch in text):
        raise CodexError(f"{text!r} holds a character that is not whole, which Codex's settings file cannot carry")
    out = []
    for ch in text:
        if ch in '"\\':
            out.append("\\" + ch)
        elif ord(ch) < 0x20 or ord(ch) == 0x7F:
            out.append(f"\\u{ord(ch):04X}")
        else:
            out.append(ch)
    return '"' + "".join(out) + '"'


def _server_block(store: Path) -> str:
    command, *args = bridge_argv(store)
    return (f"\n[mcp_servers.{SERVER}]\n# Parsica Chronicle's tool server, written by chronicle codex connect.\n"
            f"command = {_toml_string(command)}\nargs = [{', '.join(_toml_string(word) for word in args)}]\n")


def configured(text: str | None, path: Path, store: Path) -> tuple[str, list[str]]:
    """config.toml with Chronicle's tool server in it and Codex's hooks turned on, and what to tell the person."""
    before = text or ""
    found = _toml(before, path)
    notes: list[str] = []
    server = (found.get("mcp_servers") or {}).get(SERVER) if isinstance(found.get("mcp_servers"), dict) else None
    if server is not None and not is_chronicle(server):
        raise CodexError(f"{path} already has a tool server named {SERVER}, and it is not Chronicle, so nothing was "
                         f"changed. To connect Chronicle in its place, remove that one first")
    after = before
    if server is not None:
        after = _without_server(before)
        if after == before:
            raise CodexError(f"{path} names Chronicle's tool server in a form this command does not change. Take "
                             f"[mcp_servers.{SERVER}] out by hand, then run it again")
    after = _append(after, _server_block(store))
    features = found.get("features")
    hooks_on = features.get("hooks") if isinstance(features, dict) else None
    if hooks_on is False:
        notes.append(f"Codex's hooks are turned off in {path} ([features] hooks = false), and that was left as it "
                     "is. Until they are turned on, sessions get Chronicle's tools but not the journal at their "
                     "start, and no conversation copies are kept")
    elif hooks_on is not True:
        lines = after.splitlines(keepends=True)
        at = next((i for i, line in enumerate(lines) if _FEATURES_HEADER.match(line)), None)
        if at is None:
            after = _append(after, "\n[features]\nhooks = true\n")
        else:
            lines.insert(at + 1, "hooks = true\n")
            after = "".join(lines)
    check = _toml(after, path)
    written = (check.get("mcp_servers") or {}).get(SERVER)
    if written != {"command": bridge_argv(store)[0], "args": bridge_argv(store)[1:]}:
        raise CodexError(f"{path} could not be given Chronicle's tool server in a way that reads back, so nothing "
                         "was changed")
    if hooks_on is not False and (check.get("features") or {}).get("hooks") is not True:
        raise CodexError(f"Codex's hooks could not be turned on in {path} in a way that reads back, so nothing was "
                         "changed")
    return after, notes


def unconfigured(text: str | None, path: Path) -> tuple[str | None, str]:
    """config.toml without Chronicle's tool server, and what was done, in words."""
    if text is None:
        return None, f"there is no {path}"
    found = _toml(text, path)
    server = (found.get("mcp_servers") or {}).get(SERVER) if isinstance(found.get("mcp_servers"), dict) else None
    if server is None:
        return None, "it had no Chronicle tool server"
    if not is_chronicle(server):
        return None, f"its tool server named {SERVER} is not Chronicle, so it was left alone"
    after = _without_server(text)
    if after == text:
        return None, f"it names Chronicle's tool server in a form this command does not change; take it out by hand"
    after = _ending(after).lstrip("\n")
    _toml(after, path)
    return after, "Chronicle's tool server was taken out"


# ---------------------------------------------------------------------- hooks.json

def _hooks(text: str | None, path: Path) -> dict[str, Any]:
    if text is None or not text.strip():
        return {"description": DESCRIPTION, "hooks": {}}
    try:
        found = json.loads(text)
    except ValueError as exc:
        raise CodexError(f"{path} is not JSON that can be read ({exc}), so nothing was changed") from None
    if not isinstance(found, dict) or not isinstance(found.get("hooks", {}), dict):
        raise CodexError(f"{path} is not laid out as Codex's hooks are, so nothing was changed")
    found.setdefault("hooks", {})
    return found


def _is_ours(handler: Any) -> bool:
    """Whether a hook is one connect wrote: its command, or its command for Windows, runs Chronicle's hook."""
    return isinstance(handler, dict) and any(OURS.search(str(handler.get(key) or ""))
                                             for key in ("command", "commandWindows"))


def _without_ours(groups: Any) -> list[Any]:
    """An event's hook groups, without Chronicle's handlers, and without a group left with none."""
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
    route = EVENTS[event]
    command = hook_command(route, store, windows)
    handler: dict[str, Any] = {"type": "command", "command": command, "timeout": TIMEOUTS[event]}
    if windows:
        handler["commandWindows"] = command
    if event == "SessionStart":
        handler["additionalContextLimit"] = CONTEXT_LIMIT
    return handler


def hooked(text: str | None, path: Path, store: Path, windows: bool | None = None) -> str:
    """hooks.json with Chronicle's hooks in it, once each, and every other hook as it was."""
    windows = WINDOWS if windows is None else windows
    found = _hooks(text, path)
    for event in EVENTS:
        group: dict[str, Any] = {"hooks": [_handler(event, store, windows)]}
        if event == "SessionStart":
            group = {"matcher": START_MATCHER, **group}
        found["hooks"][event] = _without_ours(found["hooks"].get(event)) + [group]
    return json.dumps(found, indent=2, ensure_ascii=False) + "\n"


def unhooked(text: str | None, path: Path) -> tuple[str | None, str]:
    if text is None:
        return None, f"there is no {path}"
    found = _hooks(text, path)
    before = json.dumps(found, sort_keys=True)
    for event in list(found["hooks"]):
        groups = _without_ours(found["hooks"][event])
        if groups:
            found["hooks"][event] = groups
        else:
            del found["hooks"][event]
    if json.dumps(found, sort_keys=True) == before:
        return None, "it had no Chronicle hooks"
    if not found["hooks"] and found.get("description") == DESCRIPTION:
        del found["description"]                        # Chronicle's own words, in a file with none of its hooks
    return json.dumps(found, indent=2, ensure_ascii=False) + "\n", "Chronicle's hooks were taken out"


# ---------------------------------------------------------------------- the commands

def _say(label: str, text: str) -> None:
    print(f"  {label:<14}{text}")


def connect(folder: Path, store: Path, windows: bool | None = None) -> list[str]:
    """Write Chronicle's tool server and hooks into *folder*'s config.toml and hooks.json. Both are worked out in
    full, and checked, before either is written. Returns what to tell the person."""
    _no_link(folder, "connect")
    config_path, hooks_path = folder / "config.toml", folder / "hooks.json"
    config_before, hooks_before = _read(config_path), _read(hooks_path)
    config_after, notes = configured(config_before, config_path, store)
    hooks_after = hooked(hooks_before, hooks_path, store, windows)
    return notes + _write_each([(config_path, config_after, config_before), (hooks_path, hooks_after, hooks_before)])


def _write_each(files: list[tuple[Path, str | None, str | None]]) -> list[str]:
    """Write each file whose text changed (an after of None stays as it is), in order, and return what to tell the
    person about what was left beside them. One that cannot be written stops the rest, and its error says, besides
    its own, what the ones written before it left, so that nothing left is left unsaid."""
    left: list[str] = []
    for path, after, before in files:
        if after is None or after == before:
            continue
        try:
            note = _write(path, after, before)
        except CodexError as exc:
            raise CodexError(f"{exc}. Before that: {'. '.join(left)}" if left else str(exc)) from None
        if note is not None:
            left.append(note)
    return left


def cmd_connect(args: argparse.Namespace) -> int:
    folder = codex_folder(args.project)
    store = local.store_folder(args)
    notes = connect(folder, store)
    reach = f"sessions in {Path(args.project).expanduser()}" if args.project else "every Codex session"
    print(f"Codex is connected to Chronicle: {reach}.")
    _say("Tool server", f"{SERVER}, in {folder / 'config.toml'}")
    _say("Hooks", f"the journal at each start, and a copy of each turn, in {folder / 'hooks.json'}")
    for path in (folder / ("config.toml" + KEPT), folder / ("hooks.json" + KEPT)):
        if path.exists():
            _say("Kept", f"{path}: the file as it was before Chronicle first changed it")
    for note in notes:
        print(note + ".")
    print("When a Codex session next starts, Codex says the hooks need review. Trust them, or Chronicle's hooks do "
          "not run (its tools still work).")
    print("New Codex sessions get the journal and Chronicle's tools; sessions already open, when next started.")
    return 0


def cmd_status(args: argparse.Namespace) -> int:
    folder = codex_folder(args.project)
    config = _toml(_read(folder / "config.toml") or "", folder / "config.toml")
    server = (config.get("mcp_servers") or {}).get(SERVER) if isinstance(config.get("mcp_servers"), dict) else None
    hooks = _hooks(_read(folder / "hooks.json"), folder / "hooks.json")["hooks"]
    events = [event for event in EVENTS if any(_is_ours(handler) for group in hooks.get(event) or []
                                               if isinstance(group, dict) for handler in group.get("hooks") or [])]
    features = config.get("features") if isinstance(config.get("features"), dict) else {}
    print(f"Codex's settings: {folder}")
    if server is None:
        _say("Tool server", "not connected")
    elif is_chronicle(server):
        _say("Tool server", f"Chronicle, run by {server.get('command')}")
    else:
        _say("Tool server", f"the one named {SERVER} is not Chronicle")
    _say("Hooks", ", ".join(events) if events else "none of Chronicle's")
    _say("Hooks on", {True: "yes", False: "no: [features] hooks = false"}.get(features.get("hooks"), "not set"))
    return 0 if server is not None and is_chronicle(server) and len(events) == len(EVENTS) else 1


def cmd_disconnect(args: argparse.Namespace) -> int:
    folder = codex_folder(args.project)
    _no_link(folder, "disconnect")
    config_path, hooks_path = folder / "config.toml", folder / "hooks.json"
    config_before, hooks_before = _read(config_path), _read(hooks_path)
    config_after, config_said = unconfigured(config_before, config_path)
    hooks_after, hooks_said = unhooked(hooks_before, hooks_path)
    left = _write_each([(config_path, config_after, config_before), (hooks_path, hooks_after, hooks_before)])
    print(f"Codex: {config_path.name}: {config_said}. {hooks_path.name}: {hooks_said}.")
    for note in left:
        print(note + ".")
    return 0


def add_parsers(sub: Any) -> None:
    """chronicle codex ACTION, on the command line's subparsers."""
    codex = sub.add_parser("codex", help="connect Codex on this computer to Chronicle: connect, status, disconnect",
                           description="Connect Codex on this computer to the local Chronicle service.")
    actions = codex.add_subparsers(dest="action", required=True)

    def action(name: str, summary: str, func: Callable[[argparse.Namespace], int]) -> argparse.ArgumentParser:
        p = actions.add_parser(name, help=summary, description=summary)
        p.add_argument("--project", help="one project's folder; its sessions alone, in its .codex folder. Left out: "
                                         "every Codex session, in $CODEX_HOME, else .codex in the home folder")
        p.set_defaults(func=func)
        return p

    p = action("connect", "give Codex sessions Chronicle's tools, the journal and the conversation copies",
               cmd_connect)
    p.add_argument("--store", help=f"the store folder; default CHRONICLE_STORE_PATH, else {local.FOLDER} in your "
                                   "home folder")
    action("status", "whether Codex is connected to Chronicle", cmd_status)
    action("disconnect", "take Chronicle's tool server and hooks out of Codex's settings", cmd_disconnect)
