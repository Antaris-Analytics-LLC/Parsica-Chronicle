"""The answers setup keeps about the other programs on this computer that use Chronicle: whether it connects Claude
Code, and whether it connects Codex, for every Codex session or for one project's.

    chronicle clients   [--claude yes|no] [--codex every|no|FOLDER] [--store FOLDER]

The setup tool (skills/setup/chronicle_setup.py) runs it with each answer its install line was given, and reads the
answers back when the line is run again with none of them: an update, a repair, or setup again after a remove. So
the install line with no flags connects Claude Code and Codex as they were chosen, from Claude Code and from Codex
alike. With no answer given, it says what is kept.

The answers are kept in the store folder's settings, under local, beside the port and the token's place, and are
checked by the same rules (place.local_problem). Claude Code's answer is yes or no: yes connects its tools, and
writes Chronicle's hooks into its own settings unless its plugin brings them; no leaves it out. With no answer,
setup connects its tools, and its plugin brings the hooks. Codex's is every session or one project's folder, kept as
its full path; no takes the answer away, and setup then leaves Codex out. This command connects and disconnects
nothing itself.
"""

from __future__ import annotations

import argparse
from pathlib import Path
from typing import Any

from . import local, settings
from .place import CODEX_EVERY, LOCAL_CLAUDE, PROJECT_LONGEST, a_project_folder

CLAUDE_SAID = {
    "yes": "yes: its tools, and Chronicle's hooks in its own settings unless its plugin brings them",
    "no": "no: setup leaves Claude Code out",
    None: "not given: setup connects its tools, and its plugin brings the hooks",
}


def codex_said(answer: Any) -> str:
    if answer == CODEX_EVERY:
        return "every Codex session"
    if answer:
        return f"the Codex sessions in {answer}"
    return "not given: setup leaves Codex out"


def project_folder(given: str) -> str:
    """A project's folder as it is kept: its full path, a ~ at its start read as the home folder, and a folder
    that is there, as chronicle codex connect takes it."""
    folder = Path(given).expanduser()
    if not folder.is_absolute():
        raise local.LocalError(f"the project folder must be an absolute path, got {given!r}")
    if not a_project_folder(str(folder)):
        raise local.LocalError(f"the project folder must be a path on one line, of {PROJECT_LONGEST:,} characters at "
                               "most")
    if not folder.is_dir():
        raise local.LocalError(f"{folder} is not a folder")
    return str(folder)


def _say(label: str, text: str) -> None:
    print(f"  {label:<14}{text}")


def cmd_clients(args: argparse.Namespace) -> int:
    store = local.store_folder(args)
    changes: dict[str, Any] = {}
    if args.claude is not None:
        changes["claude"] = args.claude
    if args.codex is not None:
        changes["codex"] = None if args.codex == "no" else CODEX_EVERY if args.codex == CODEX_EVERY \
            else project_folder(args.codex)
    if changes:
        if not store.is_dir():
            raise local.LocalError(f"there is no store folder at {store} yet; setup makes it")
        try:
            saved = settings.read(store)
            mine = {**settings.local(saved), **changes}
            settings.write(store, {**saved, settings.LOCAL: {name: value for name, value in mine.items()
                                                             if value is not None}})
        except settings.SettingsError as exc:
            raise local.LocalError(str(exc)) from None
    kept = local.chosen(store)
    print(f"The answers setup keeps, in {settings.path(store)}:")
    _say("Claude Code", CLAUDE_SAID.get(kept.get("claude"), CLAUDE_SAID[None]))
    _say("Codex", codex_said(kept.get("codex")))
    print("This command connects and disconnects nothing; setup does, each time it runs.")
    return 0


def add_parsers(sub: Any) -> None:
    """chronicle clients, on the command line's subparsers."""
    summary = "the answers setup keeps about Claude Code and Codex: say them, or change one"
    p = sub.add_parser("clients", help=summary, description=summary + ". Setup run again connects them as kept.")
    p.add_argument("--claude", choices=LOCAL_CLAUDE,
                   help="yes: setup connects Claude Code, its tools and, unless its plugin brings them, Chronicle's "
                        "hooks in its own settings. no: setup leaves Claude Code out")
    p.add_argument("--codex", metavar="every|no|FOLDER",
                   help="every: setup connects every Codex session. FOLDER: the sessions of one project, by the "
                        "project folder's full path. no: setup leaves Codex out")
    p.add_argument("--store", help=f"the store folder; default CHRONICLE_STORE_PATH, else {local.FOLDER} in your "
                                   "home folder")
    p.set_defaults(func=cmd_clients)
