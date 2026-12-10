#!/usr/bin/env python3
"""Set Parsica Chronicle up on this computer, from the copy of its code this file sits in.

    python3 chronicle_setup.py install   [--token-store file|keychain] [--backups rolling|all|manual]
                                         [--port N] [--no-login-start] [--store FOLDER] [--python PATH]
                                         [--no-claude | --claude-hooks] [--codex | --codex-project FOLDER]
                                         [--cloud] [--host fly|render]
    python3 chronicle_setup.py fly
    python3 chronicle_setup.py status    [--store FOLDER]
    python3 chronicle_setup.py remove    [--store FOLDER] [--codex-project FOLDER]

The setup skill runs it, from Claude Code or from Codex, and a person can run it the same way. install works in four
steps, and says what each one did:

1. Python. It finds a Python 3.12 or newer on this computer: the one running this file, the ones on the PATH, the
   py launcher on Windows, and the places each system's installers put one. With none, it says what to install, and
   stops before it changes anything.
2. The program. It makes Chronicle's program folder, a Python virtual environment inside the store folder, and
   installs Chronicle into it from this copy of the code. Chronicle's three packages come from the Python Package
   Index, so this step needs the network.
3. The service. It runs chronicle local setup with the choices it was given: the store folder, the token, the login
   entry, the backups, and the service itself.
4. Claude Code. When the claude command is on this computer, it connects Claude Code to the service for every
   project (claude mcp add, at user scope). The Claude Code plugin's own hooks do the rest. Set up from Codex, where
   Claude Code may have no Chronicle plugin, --claude-hooks writes the same hooks into Claude Code's own settings
   too (chronicle claude connect), and none while the plugin is installed and on; once written, they are kept up
   to date by every install after. With --codex, it also connects every Codex session (chronicle codex connect), or
   with --codex-project the sessions of one project; with --no-claude, Codex alone.

Run again, it updates the program from this copy of the code, and keeps the store, the token and every choice. The
answers about Claude Code and Codex are kept too: the program keeps them in the store folder's settings (chronicle
clients), so the install line with none of --no-claude, --claude-hooks, --codex and --codex-project connects them as
they were chosen, after a remove as well, and one of them given again takes the place of the one kept. It also
rebuilds a program folder whose Python has gone. status says what is set up, and what is kept. remove stops the
service and takes the login entry and Claude Code's and Codex's connections away; the store, the answers and the
program folder stay where they are.

With --cloud, or with --host, which names where the person's Chronicle in the cloud runs, install sets up no service
on this computer: it puts the program in place, connects Claude Code and Codex, and ends with the one line the
person runs in their own terminal, where the token is made or pasted. With --host that line carries it, and never
asks where their Chronicle runs. fly says whether Fly.io's own tool is on this computer, and gives the line Fly.io's
documentation installs it with when it is not, so that it can be installed before the person runs their line.

This file runs on any Python 3.8 or newer and uses only the standard library, so that it can say what is missing on
a computer whose Python is older than Chronicle needs. It never reads, prints or asks for the token.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

NEEDED = (3, 12)                        # the oldest Python Chronicle runs on
MINORS = (16, 15, 14, 13, 12)           # the Python 3 versions looked for by name, newest first
HERE = Path(__file__).resolve().parent
SOURCE = HERE.parent.parent             # this copy of Chronicle's code: the plugin's folder, or a checkout
FOLDER = ".chronicle"                   # the store folder, in the home folder, as local mode has it
PROGRAM = "program"                     # Chronicle's program folder, inside the store folder
LOG = "setup.log"                       # in the store folder: everything the last install printed
SERVER = "chronicle"                    # the name Claude Code knows Chronicle's tool server by
# What takes the Claude Code plugin itself away, in a terminal: the plugin's name, at the marketplace's name.
PLUGIN_REMOVE = "claude plugin uninstall parsica-chronicle@parsica-chronicle"
TOKEN_STORES = ("file", "keychain")
BACKUPS = ("rolling", "all", "manual")
HOSTS = ("fly", "render")               # where a Chronicle in the cloud runs, as chronicle cloud setup --host takes it
# Fly.io's own tool, for a Chronicle at Fly.io: its two names, and the lines Fly.io's documentation gives to install
# it (https://fly.io/docs/flyctl/install/, December 2026), as the program has them too (fly.py).
FLY_NAMES = ("fly", "flyctl")
FLY_INSTALL_BREW = "brew install flyctl"                                                # a Mac that has Homebrew
FLY_INSTALL_WINDOWS = 'powershell -Command "iwr https://fly.io/install.ps1 -useb | iex"'
FLY_INSTALL_SCRIPT = "curl -L https://fly.io/install.sh | sh"                           # anywhere else
# Where chronicle local setup's own advice on connecting a tool begins. This file does the connecting itself, so
# the advice is left out of what it shows.
NEXT_STEPS = "\nNext, connect a tool to it."
# What each Python is asked, to say which version it is and where it lives. The base interpreter is the one asked
# for, so that a program folder is never built on top of another virtual environment.
PROBE = ("import json, sys; print(json.dumps({'version': list(sys.version_info[:3]), "
         "'final': sys.version_info.releaselevel == 'final', "
         "'executable': getattr(sys, '_base_executable', '') or sys.executable}))")
QUICK = 60                              # seconds a quick question to a program may take
LONG = 900                              # seconds an install may take: the first one fetches every package

PLATFORM = sys.platform                 # tests stand another system in here


class SetupError(Exception):
    """Setup cannot go on. The message says why, and what to do about it."""


def run(argv, timeout=QUICK):
    """Run a program with nothing on its input. Returns its exit status and everything it printed. Tests put a
    stand-in here, so that no test runs a real program."""
    try:
        done = subprocess.run([str(word) for word in argv], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                              stderr=subprocess.STDOUT, timeout=timeout)
    except FileNotFoundError:
        return 127, "not found"
    except subprocess.TimeoutExpired:
        return 124, "it did not finish within %d seconds" % timeout
    except OSError as exc:
        return 126, type(exc).__name__
    return done.returncode, done.stdout.decode("utf-8", "replace")


def which(name):
    """The full path of a program on the PATH, or None. Tests put a stand-in here."""
    return shutil.which(name)


def which_in(name, folder):
    """The full path of a program in one folder, or None. Tests put a stand-in here."""
    return shutil.which(name, path=str(folder))


def exists(path):
    """Whether a file is there. Tests put a stand-in here."""
    return os.path.exists(str(path))


def running_python():
    """The Python running this file: its version, whether it is a final release, and its base interpreter. Tests put
    a stand-in here."""
    return (tuple(sys.version_info[:3]), sys.version_info.releaselevel == "final",
            getattr(sys, "_base_executable", "") or sys.executable)


def say(label, text):
    print("%-14s%s" % (label + ":", text))
    sys.stdout.flush()


def last_lines(text, count=6):
    lines = [line.rstrip() for line in text.strip().splitlines() if line.strip()]
    return "\n".join(lines[-count:])


# What PowerShell reads as one plain word wherever it stands in a line, and every mark it takes for a single quote
# and for a double one: the program's own rule, word for word (extras.py), which a test holds the two to.
PLAIN = re.compile(r"[\w\\/:.\-~=+%\[\]@]+")
SINGLE = "'\u2018\u2019\u201a\u201b"
DOUBLE = '"\u201c\u201d\u201e'


def powershell(word):
    """One word of a line as PowerShell needs it. A plain word stays as it is. A word with a space or another mark
    of PowerShell's own goes in double quotes, as Windows programs read their command line. Inside those, a dollar
    sign or a backquote would still be read as PowerShell's, so a word with one goes in single quotes, where
    nothing is, with each single quote in it doubled."""
    if PLAIN.fullmatch(word) and not word.startswith("@"):
        return word
    # A backslash at the end of a quoted word would take the closing quote with it on its way to the program, so
    # each one there is doubled, as Windows programs read their command line.
    ending = "\\" * (len(word) - len(word.rstrip("\\")))
    if any(mark in word for mark in "$`" + DOUBLE):
        return "'" + "".join(mark * 2 if mark in SINGLE else mark for mark in word) + ending + "'"
    return '"' + word + ending + '"'


def join(argv):
    """A command as a person would type it on this system: in a POSIX shell, or on Windows in PowerShell, which
    Windows opens as its terminal."""
    words = [str(word) for word in argv]
    return " ".join(powershell(word) for word in words) if PLATFORM == "win32" else shlex.join(words)


def to_type(argv):
    """A command a person types as a line of its own. In PowerShell a line that begins with a quoted path, as one
    does when a folder on the way has a space in its name, is read as text and not run, so such a line has
    PowerShell's call operator, & and a space, in front. Anywhere else, and with no quote first, the line is
    join()'s."""
    line = join(argv)
    return "& " + line if PLATFORM == "win32" and line[:1] in ('"', "'") else line


# ---------------------------------------------------------------------- this copy of the code

def source_version():
    """The version of this copy of Chronicle's code."""
    if not (SOURCE / "pyproject.toml").is_file():
        raise SetupError("this file is not inside a copy of Chronicle's code: %s has no pyproject.toml" % SOURCE)
    init = SOURCE / "src" / "parsica_chronicle" / "__init__.py"
    try:
        found = re.search(r'^__version__ = "([^"]+)"', init.read_text(encoding="utf-8"), re.M)
    except OSError:
        found = None
    if not found:
        raise SetupError("%s does not say which version of Chronicle it is" % init)
    return found.group(1)


# ---------------------------------------------------------------------- the store folder and the program folder

def default_store(env=None):
    """The store folder local mode uses: CHRONICLE_STORE_PATH when it is set, else .chronicle in the home folder."""
    env = os.environ if env is None else env
    named = (env.get("CHRONICLE_STORE_PATH") or "").strip()
    return Path(named) if named else Path.home() / FOLDER


def store_of(args):
    path = Path(args.store).expanduser() if args.store else default_store()
    if not path.is_absolute():
        raise SetupError("the store folder must be an absolute path, got %r" % str(path))
    return path


def program_python(program):
    if PLATFORM == "win32":
        return program / "Scripts" / "python.exe"
    return program / "bin" / "python"


def codex_folder(env=None):
    """Codex's own settings folder: $CODEX_HOME, else .codex in the home folder."""
    env = os.environ if env is None else env
    named = (env.get("CODEX_HOME") or "").strip()
    return Path(named).expanduser() if named else Path.home() / ".codex"


def claude_folder(env=None):
    """Claude Code's own settings folder: $CLAUDE_CONFIG_DIR, else .claude in the home folder."""
    env = os.environ if env is None else env
    named = (env.get("CLAUDE_CONFIG_DIR") or "").strip()
    return Path(named).expanduser() if named else Path.home() / ".claude"


def claude_hooks_written(env=None):
    """Whether Claude Code's own settings hold the hooks chronicle claude connect writes, each running Chronicle's
    hook, as one command line or as a program and its words. Read here, without the program."""
    try:
        hooks = json.loads((claude_folder(env) / "settings.json").read_text(encoding="utf-8")).get("hooks")
    except (OSError, ValueError, AttributeError):
        return False
    return bool(re.search(r"parsica_chronicle\W{0,6}hook\b", json.dumps(hooks or {})))


def chronicle_command(program):
    """Chronicle's own command, in the program folder."""
    if PLATFORM == "win32":
        return program / "Scripts" / "chronicle.exe"
    return program / "bin" / "chronicle"


def _saved(store):
    """What an earlier setup saved in the store folder's settings, or nothing."""
    try:
        saved = json.loads((store / "settings.json").read_text(encoding="utf-8")).get("local", {})
        return saved if isinstance(saved, dict) else {}
    except (OSError, ValueError, AttributeError):
        return {}


def saved_token_store(store):
    """Where an earlier setup keeps the token, read from the store folder's settings, or None."""
    return _saved(store).get("token")


def cloud_address(store):
    """The web address of the Chronicle in the cloud this computer connects to, or None: one store folder is a
    local service's or a cloud Chronicle's."""
    found = _saved(store).get("cloud")
    return found if isinstance(found, str) and found else None


def local_here(store):
    """Whether a local service is set up in this store folder, and not removed: told by the folder's settings, the
    port and the backups only local setup chooses, never by whether a token file happens to be there."""
    saved = _saved(store)
    return (cloud_address(store) is None and saved.get("removed") is not True
            and (saved.get("port") is not None or saved.get("backups") is not None))


def given_answers(args):
    """The answers about Claude Code and Codex on this install line, as chronicle clients takes them: claude yes or
    no, and codex every or one project's folder. --codex-project wins over --codex, as it always has."""
    given = {}
    if args.no_claude or args.claude_hooks:
        given["claude"] = "no" if args.no_claude else "yes"
    if args.codex_project:
        given["codex"] = args.codex_project
    elif args.codex:
        given["codex"] = "every"
    return given


def kept_answers(store):
    """The answers an earlier install kept in the store folder's settings (chronicle clients): claude yes or no, and
    codex every or one project's full path. One never given is not there."""
    saved = _saved(store)
    kept = {}
    if saved.get("claude") in ("yes", "no"):
        kept["claude"] = saved["claude"]
    if isinstance(saved.get("codex"), str) and saved["codex"]:
        kept["codex"] = saved["codex"]
    return kept


def kept_project(store):
    """The one project's folder Codex was connected for, as kept, or None."""
    codex = kept_answers(store).get("codex")
    return codex if codex not in (None, "every") else None


# ---------------------------------------------------------------------- finding a Python

class Python(object):
    def __init__(self, executable, version):
        self.executable = str(executable)
        self.version = tuple(version)

    def label(self):
        return ".".join(str(part) for part in self.version)


def probe(command):
    """Ask a Python which version it is. Returns (version, final, executable), or None when it does not answer."""
    code, out = run(list(command) + ["-c", PROBE])
    if code != 0:
        return None
    for line in reversed(out.splitlines()):
        try:
            info = json.loads(line)
            return tuple(int(part) for part in info["version"]), bool(info["final"]), str(info["executable"])
        except (ValueError, KeyError, TypeError):
            continue
    return None


def _apple_python(path):
    """Apple's own python3, which is 3.9. Where the developer tools are not installed, running it opens a window
    that offers to install them, so it is never run."""
    return PLATFORM == "darwin" and str(path) in ("/usr/bin/python3", "/usr/bin/python")


def candidates(env=None):
    """Commands that may start a Python 3.12 or newer on this computer, most likely first."""
    env = os.environ if env is None else env
    found = []

    def add(*command):
        command = [str(word) for word in command]
        if command not in found:
            found.append(command)

    for name in ["python3.%d" % minor for minor in MINORS] + ["python3", "python"]:
        path = which(name)
        if path and not _apple_python(path):
            add(path)
    if PLATFORM == "win32":
        if which("py"):
            for minor in MINORS:
                add("py", "-3.%d" % minor)
        local = env.get("LOCALAPPDATA")
        if local:
            for minor in MINORS:
                path = Path(local) / "Programs" / "Python" / ("Python3%d" % minor) / "python.exe"
                if exists(path):
                    add(path)
    elif PLATFORM == "darwin":
        for minor in MINORS:
            for path in ("/opt/homebrew/bin/python3.%d" % minor, "/usr/local/bin/python3.%d" % minor,
                         "/Library/Frameworks/Python.framework/Versions/3.%d/bin/python3" % minor):
                if exists(path):
                    add(path)
    else:
        for minor in MINORS:
            for path in ("/usr/local/bin/python3.%d" % minor, "/usr/bin/python3.%d" % minor):
                if exists(path):
                    add(path)
    return found


def find_python(given=None, env=None):
    """The Python 3.12 or newer to install Chronicle with, and the older ones found on the way.

    With *given*, that one and no other. Otherwise the Python running this file when it is new enough, since it is
    the one the person already uses; else the newest one found."""
    running = running_python()
    too_old = []
    if given:
        commands = [[given]]
    elif running[0][:2] >= NEEDED and running[1]:
        return Python(running[2], running[0]), too_old
    else:
        too_old.append((running[0], running[2]))
        commands = candidates(env)
    best = None
    seen = set()
    for command in commands:
        found = probe(command)
        if found is None:
            continue
        version, final, executable = found
        if executable in seen:
            continue
        seen.add(executable)
        if version[:2] >= NEEDED and final:
            if best is None or version > best.version:
                best = Python(executable, version)
        elif (version, executable) not in too_old:
            too_old.append((version, executable))
    if given and best is None:
        raise SetupError("%s is not a Python %d.%d or newer that this file could run" % ((given,) + NEEDED))
    return best, too_old


def no_python(too_old):
    """What to tell a person whose computer has no Python 3.12 or newer."""
    lines = ["no Python %d.%d or newer was found on this computer. Chronicle needs one." % NEEDED]
    for version, executable in too_old:
        lines.append("  Found Python %s at %s, which is too old." % (".".join(str(p) for p in version), executable))
    if PLATFORM == "darwin":
        lines.append("Install one from python.org (the macOS installer), or with Homebrew: brew install python@3.13")
    elif PLATFORM == "win32":
        lines.append("Install one from python.org (the Windows installer), or with: winget install Python.Python.3.13")
    else:
        lines.append("Install one with this computer's package manager, or from python.org. On Ubuntu and Debian, "
                     "install its venv package with it, such as python3.13-venv.")
    lines.append("Then run setup again. Nothing was changed.")
    return "\n".join(lines)


# ---------------------------------------------------------------------- the program folder

def program_state(program):
    """What the program folder is: ("none", None), ("working", version), ("broken", None) when its Python has
    gone, or ("other", None) when something else is there."""
    if not program.exists() or (program.is_dir() and not any(program.iterdir())):
        return "none", None
    if not program.is_dir() or not (program / "pyvenv.cfg").is_file():
        return "other", None
    found = probe([program_python(program)])
    if found is None or found[0][:2] < NEEDED:
        return "broken", None
    return "working", found[0]


def installed_version(program):
    """The version of the Chronicle installed in the program folder, or None."""
    code, out = run([program_python(program), "-m", "parsica_chronicle", "--version"])
    found = re.search(r"chronicle (\S+)", out) if code == 0 else None
    return found.group(1) if found else None


def make_program(python, program, rebuild):
    argv = [python.executable, "-m", "venv"] + (["--clear"] if rebuild else []) + [program]
    code, out = run(argv, timeout=LONG)
    if code == 0:
        return
    if "ensurepip" in out:
        raise SetupError("this Python cannot make a program folder yet. On Ubuntu and Debian, that part of Python "
                         "comes in a package of its own. Install it, then run setup again:\n"
                         "  sudo apt install python%d.%d-venv" % python.version[:2])
    raise SetupError("the program folder could not be made with %s:\n%s" % (python.executable, last_lines(out)))


def install_chronicle(program, store, keychain):
    """Install Chronicle into the program folder from this copy of the code, with what pip says kept in the store
    folder's setup.log."""
    target = str(SOURCE) + ("[keychain]" if keychain else "")
    argv = [program_python(program), "-m", "pip", "install", "--disable-pip-version-check", "--no-input",
            "--upgrade", target]
    code, out = run(argv, timeout=LONG)
    try:
        (store / LOG).write_text(join(argv) + "\n\n" + out, encoding="utf-8")
    except OSError:
        pass
    if code != 0:
        raise SetupError("Chronicle could not be installed into %s. The end of what pip said:\n%s\n"
                         "All of it is in %s. Chronicle's packages come from the Python Package Index, so this "
                         "step needs the network." % (program, last_lines(out), store / LOG))


# ---------------------------------------------------------------------- Claude Code

def bridge_argv(program, store):
    """The command Claude Code starts Chronicle's tool server with: the bridge, by the program folder's Python."""
    argv = [str(program_python(program)), "-m", "parsica_chronicle", "mcp"]
    if store != Path.home() / FOLDER:
        argv += ["--store", str(store)]
    return argv


def registered(text):
    """What claude mcp get said about a tool server: its scope, command and arguments."""
    found = {}
    for line in text.splitlines():
        label, colon, value = line.strip().partition(":")
        if colon and label in ("Scope", "Command", "Args"):
            found[label.lower()] = value.strip()
    return found


def _same_path(one, other):
    if PLATFORM == "win32":
        return one.replace("/", "\\").lower() == other.replace("/", "\\").lower()
    return one == other


def is_chronicle(entry):
    """Whether a tool server Claude Code knows is a Chronicle bridge: this program's, an older one, or the one
    docs/connect.md's hand-written line adds."""
    command, args = entry.get("command", ""), entry.get("args", "")
    name = command.replace("\\", "/").rsplit("/", 1)[-1].lower()
    return ("parsica_chronicle mcp" in args) or (name in ("chronicle", "chronicle.exe") and args.startswith("mcp"))


def scope_word(scope):
    for word in ("user", "local", "project"):
        if scope.lower().startswith(word):
            return word
    return "user"


def connect_claude(program, store):
    """Connect Claude Code to Chronicle for every project. Returns what was done, in words."""
    argv = bridge_argv(program, store)
    by_hand = "claude mcp add --scope user %s -- %s" % (SERVER, join(argv))
    claude = which("claude")
    if not claude:
        return False, "not connected yet: the claude command is not on this computer's PATH. Run this where it is:\n" \
                      "  " + by_hand
    code, out = run([claude, "mcp", "get", SERVER])
    if code == 0:
        entry = registered(out)
        if _same_path(entry.get("command", ""), argv[0]) and entry.get("args", "") == " ".join(argv[1:]):
            return True, "already connected, for every project"
        if not is_chronicle(entry):
            return False, ("not connected: Claude Code already has a tool server named %s, and it is not "
                           "Chronicle, so it was left alone. To connect Chronicle in its place, remove that one with "
                           "claude mcp remove %s, then run setup again." % (SERVER, SERVER))
        scope = scope_word(entry.get("scope", ""))
        if scope == "user":                             # an older Chronicle connection: this one takes its place
            run([claude, "mcp", "remove", SERVER, "-s", "user"])
    code, out = run([claude, "mcp", "add", "--scope", "user", SERVER, "--"] + argv)
    if code != 0:
        return False, "not connected: claude mcp add said:\n%s\nTo connect it by hand:\n  %s" % (last_lines(out),
                                                                                                by_hand)
    return True, "connected, for every project (claude mcp add, user scope)"


def connect_claude_hooks(program, store):
    """Chronicle's hooks in Claude Code's own settings, or none where its plugin brings them: chronicle claude
    connect, which says which. Returns whether it worked, and what it said, in lines."""
    if not which("claude") and not claude_folder().is_dir():
        return True, ["left out: Claude Code is not on this computer"]
    code, out = run([program_python(program), "-m", "parsica_chronicle", "claude", "connect", "--store", store])
    if code != 0:
        return False, ["not written: %s" % last_lines(out, 2)]
    return True, [line.strip() for line in out.strip().splitlines() if line.strip()] or ["written"]


def disconnect_claude(program, store):
    claude = which("claude")
    if not claude:
        return "the claude command is not on this computer's PATH, so its connection, if any, was left as it is"
    code, out = run([claude, "mcp", "get", SERVER])
    if code != 0:
        return "it was not connected"
    entry = registered(out)
    if not is_chronicle(entry):
        return "its tool server named %s is not Chronicle, so it was left alone" % SERVER
    code, out = run([claude, "mcp", "remove", SERVER, "-s", scope_word(entry.get("scope", ""))])
    if code != 0:
        return "claude mcp remove said: %s" % last_lines(out, 2)
    return "Chronicle's connection was removed"


# ---------------------------------------------------------------------- Fly.io's own tool

def fly_folders(env=None):
    """The folders Fly.io's own installers put fly in, in the order they are looked in: the bin folder of
    $FLYCTL_INSTALL when it is set, then .fly/bin in the home folder, as the program looks in them too (fly.py)."""
    env = os.environ if env is None else env
    named = (env.get("FLYCTL_INSTALL") or "").strip()
    folders = [Path(named).expanduser() / "bin"] if named else []
    home = Path.home() / ".fly" / "bin"
    return folders if home in folders else folders + [home]


def find_fly():
    """Fly.io's own tool on this computer, fly or flyctl, its other name: on the PATH, or else in a folder Fly.io's
    installers put it in, where the person's line finds it too. None when it is not there."""
    for name in FLY_NAMES:
        found = which(name)
        if found:
            return found
    for folder in fly_folders():
        for name in FLY_NAMES:
            found = which_in(name, folder)
            if found:
                return found
    return None


def fly_install_line():
    """The line Fly.io's own documentation gives to install fly on this system: Homebrew's on a Mac that has
    Homebrew, PowerShell's on Windows, and Fly.io's install script anywhere else."""
    if PLATFORM == "win32":
        return FLY_INSTALL_WINDOWS
    if PLATFORM == "darwin" and which("brew"):
        return FLY_INSTALL_BREW
    return FLY_INSTALL_SCRIPT


def say_fly():
    """Say whether Fly.io's own tool is on this computer: where it is, or the line that installs it and the one that
    looks again. Whether it was found."""
    found = find_fly()
    if found:
        say("Fly.io", "its own tool, fly, is on this computer: %s" % found)
        return True
    say("Fly.io", "its own tool, fly, is not on this computer: not on the PATH, nor in %s, where Fly.io's installer "
                  "puts it. Chronicle's line for Fly.io stops without it. Fly.io's own documentation installs it "
                  "with:" % " or ".join(str(folder) for folder in fly_folders()))
    print("  " + fly_install_line())
    print("Run that line, then this one, which looks again:")
    print("  " + to_type([sys.executable, Path(__file__).resolve(), "fly"]))
    return False


def cmd_fly(args):
    return 0 if say_fly() else 1


# ---------------------------------------------------------------------- the commands

def keep_answers(program, store, given):
    """Keep the answers this install line was given by the program's own command, so that the line run again with
    none of them keeps them. One the program refuses stops setup, before anything is set up or connected."""
    if not given:
        return
    words = []
    for name in ("claude", "codex"):
        if name in given:
            words += ["--" + name, given[name]]
    code, out = run([program_python(program), "-m", "parsica_chronicle", "clients", "--store", store] + words)
    if code != 0:
        raise SetupError("the answers about Claude Code and Codex could not be kept:\n%s" % last_lines(out, 3))


def start_again(program, store):
    """Start the local service again that this install stopped for the update, when setup stops before local setup
    has brought it back, and say how that went."""
    code, out = run([program_python(program), "-m", "parsica_chronicle", "local", "start", "--store", store])
    if code == 0:
        return "Chronicle's service, stopped for the update, was started again."
    return "Chronicle's service, stopped for the update, did not start again:\n%s" % last_lines(out, 2)


def cmd_install(args):
    store = store_of(args)
    asked = args.cloud or args.host is not None         # --host names where it runs in the cloud, so it is one too
    cloud = asked or cloud_address(store) is not None
    if asked and local_here(store):
        raise SetupError("Chronicle runs on this computer as a local service, in %s. One store folder is one or the "
                         "other. To connect this computer to a Chronicle in the cloud instead, first run this file's "
                         "remove: it keeps the store and everything in it." % store)
    version = source_version()
    python, too_old = find_python(args.python)
    if python is None:
        raise SetupError(no_python(too_old))
    say("Python", "%s, %s" % (python.label(), python.executable))

    program = store / PROGRAM
    state, _found = program_state(program)
    if state == "other":
        raise SetupError("%s is there, and it is not Chronicle's program folder. Move it somewhere else, then run "
                         "setup again." % program)
    if not store.exists():
        try:
            store.mkdir(mode=0o700, parents=True)
        except OSError as exc:
            raise SetupError("%s cannot be made: %s" % (store, type(exc).__name__))
    before = installed_version(program) if state == "working" else None
    stopped = False
    if state == "working":
        # Stopped first, so that the service comes back on the code installed now. It is started again below.
        code, out = run([program_python(program), "-m", "parsica_chronicle", "local", "stop", "--store", store])
        stopped = code == 0 and "Chronicle has stopped." in out          # and not "Chronicle was not running."
    if state != "working" or args.python:
        make_program(python, program, rebuild=state != "none")
    keychain = args.token_store == "keychain" or (args.token_store is None and saved_token_store(store) == "keychain")
    install_chronicle(program, store, keychain)
    now = installed_version(program)
    if now is None:
        raise SetupError("Chronicle was installed into %s, but it does not start. All that pip said is in %s."
                         % (program, store / LOG))
    note = ""
    if before and before != now:
        note = " (it was %s)" % before
    elif before:
        note = " (already this version; installed again)"
    say("Program", "Chronicle %s%s, in %s" % (now, note, program))
    if now != version:
        say("Note", "this copy of the code says it is %s, and %s was installed." % (version, now))
    given = given_answers(args)
    try:
        keep_answers(program, store, given)
    except SetupError as refused:
        if not stopped:
            raise
        # A refused answer stops setup before local setup brings back the service stopped above, so it is started
        # again here, as it was before this install.
        raise SetupError("%s\n%s" % (refused, start_again(program, store)))
    answers = dict(kept_answers(store), **given)          # what this line says wins over what was kept
    claude, codex = answers.get("claude"), answers.get("codex")

    if cloud:
        up = True                                       # nothing runs on this computer: the service is in the cloud
    else:
        argv = [program_python(program), "-m", "parsica_chronicle", "local", "setup", "--store", store]
        for flag, value in (("--token-store", args.token_store), ("--backups", args.backups), ("--port", args.port)):
            if value is not None:
                argv += [flag, value]
        if args.no_login_start:
            argv.append("--no-login-start")
        code, out = run(argv, timeout=LONG)
        if code not in (0, 1):
            raise SetupError("chronicle local setup stopped:\n%s" % last_lines(out, 3))
        print("")
        print(out.split(NEXT_STEPS)[0].rstrip())
        print("")
        up = code == 0

    if claude == "no":
        connected = False
        said = "left out: --no-claude" if args.no_claude else ("left out, as answered at an earlier install "
                                                               "(--no-claude). To connect it, run install again with "
                                                               "--claude-hooks.")
    else:
        connected, said = connect_claude(program, store)
    say("Claude Code", said)
    claude_ok = connected or claude == "no"
    hooks_ok = True
    if claude != "no" and (claude == "yes" or claude_hooks_written()):
        hooks_ok, lines = connect_claude_hooks(program, store)
        say("Claude hooks", lines[0])
        for line in lines[1:]:
            print("  " + line)

    codex_ok = True
    if codex:
        argv = [program_python(program), "-m", "parsica_chronicle", "codex", "connect", "--store", store]
        if codex != "every":
            argv += ["--project", codex]
        code, out = run(argv)
        codex_ok = code == 0
        if codex_ok:
            say("Codex", out.strip().splitlines()[0] if out.strip() else "connected")
            for line in out.strip().splitlines()[1:]:
                print("  " + line.strip())
        else:
            say("Codex", "not connected: %s" % last_lines(out, 2))
        if not which("codex"):
            print("  The codex command is not on this computer's PATH yet; Codex reads these settings once it is.")
    codex_ok = codex_ok and hooks_ok                   # the connections besides Claude Code's tools, all made

    chronicle = chronicle_command(program)
    store_words = [] if store == Path.home() / FOLDER else ["--store", store]
    if cloud:
        return _cloud_next(program, store, chronicle, store_words, args, claude_ok, codex_ok)
    print("")
    print("Next:")
    if connected:
        print("- Start a new Claude Code session. It opens with the journal and has Chronicle's tools. Sessions "
              "that were already open get them when they are next started.")
    if not up:
        print("- The service did not answer yet. Its log is %s." % (store / "local.log"))
    print("- The journal in a browser:  " + to_type([chronicle, "local", "open"] + store_words))
    print("- What is set up:            " + to_type([sys.executable, Path(__file__).resolve(), "status"]
                                                    + store_words))
    print("- Conversation copies are on: each session's prompts and replies are kept in the store. To turn them "
          "off, run " + to_type([chronicle, "copies", "off", "--store", store]) + ", then "
          + to_type([chronicle, "local", "stop"] + store_words) + " and " + to_type([chronicle, "local", "start"]
                                                                                  + store_words) + ".")
    return 0 if up and claude_ok and codex_ok else 1


def _cloud_next(program, store, chronicle, store_words, args, claude_ok, codex_ok):
    """What comes after the install for a Chronicle in the cloud: the one line the person runs in their own
    terminal, while the token has not been given yet, or how it stands once it has."""
    print("")
    if cloud_address(store) is not None and saved_token_store(store) is not None:
        # Set up before: setup asks nothing now, and switches the connection back on after a remove.
        code, out = run([program_python(program), "-m", "parsica_chronicle", "cloud", "setup", "--store", store],
                        timeout=LONG)
        if code != 0:
            say("Cloud", "not switched on: %s" % last_lines(out, 3))
            return 1
        code, out = run([program_python(program), "-m", "parsica_chronicle", "cloud", "status", "--store", store])
        say("Cloud", "connected to %s" % cloud_address(store))
        print(out.rstrip())
        print("")
        print("Next:")
        print("- Start a new Claude Code session. It opens with the journal and has Chronicle's tools.")
        return 0 if code == 0 and claude_ok and codex_ok else 1
    host = args.host
    words = [chronicle, "cloud", "setup"] + store_words
    if host:
        words += ["--host", host]                       # the person said where it runs: their line never asks
    if args.token_store:
        words += ["--token-store", args.token_store]
    if host != "render":
        words += ["--code", SOURCE]                     # what Fly.io builds it from, when it runs there
    if host == "fly":
        say_fly()                                       # said first: fly is installed before the line is run
        print("")
    print("One step is yours, in your own terminal, not in this session, so the token never passes through the "
          "conversation. Open a terminal and run:")
    print("  " + to_type(words))
    fly_words = "At Fly.io it makes it for you with Fly.io's own tool, and nothing is pasted."
    render_words = "At Render it asks for its web address, then for its token at a hidden prompt, and checks both."
    not_made = "If it is not made there yet, press Enter at the address, and it says how to make it."
    if host == "fly":
        print("It is the line for Fly.io, so it does not ask where your Chronicle runs. " + fly_words)
        # A second app at Fly.io is the person's money, so the line asks before it makes one. This says so first.
        print("Before it makes anything it asks \"Make a new one?\": a new Chronicle is a paid machine on your "
              "Fly.io account, and pressing Enter there makes nothing. If yours already runs, made from another "
              "computer, answer no: it then gives the line that connects this computer to yours.")
    elif host == "render":
        print("It is the line for Render, so it does not ask where your Chronicle runs. " + render_words + " "
              + not_made)
    else:
        print("It asks where your Chronicle runs. " + fly_words + " " + render_words)
    print("")
    print("Next:")
    print("- After that, start a new Claude Code session. It opens with the journal and has Chronicle's tools.")
    return 0 if claude_ok and codex_ok else 1


def cmd_status(args):
    store = store_of(args)
    version = source_version()
    program = store / PROGRAM
    say("This code", "Chronicle %s, %s" % (version, SOURCE))
    state, _found = program_state(program)
    if state == "none":
        say("Program", "not set up on this computer yet. To set it up, run this file's install.")
        return 1
    if state == "other":
        say("Program", "%s is there, and it is not Chronicle's program folder." % program)
        return 1
    if state == "broken":
        say("Program", "%s is there, but the Python it was made with has gone. Run install again to rebuild it."
            % program)
        return 1
    now = installed_version(program)
    if now == version:
        say("Program", "Chronicle %s, in %s" % (now, program))
    else:
        say("Program", "Chronicle %s, in %s. This copy of the code is %s: run install to update it."
            % (now, program, version))
    cloud = cloud_address(store) is not None
    kept = kept_answers(store)
    code, out = run([program_python(program), "-m", "parsica_chronicle", "cloud" if cloud else "local", "status",
                     "--store", store])
    print(out.rstrip())
    claude = which("claude")
    if not claude:
        say("Claude Code", "the claude command is not on this computer's PATH, so this could not be checked")
    elif code != 0 and not cloud:
        # claude mcp get starts the tool server to try it, and Chronicle's bridge starts the service when it is
        # down. A service someone stopped stays stopped, so the connection is not checked while it is.
        say("Claude Code", "not checked while the service is stopped: checking would start it")
    else:
        found, out = run([claude, "mcp", "get", SERVER])
        entry = registered(out) if found == 0 else {}
        if found != 0 and kept.get("claude") == "no":
            say("Claude Code", "not connected, as answered at install (--no-claude). To connect it, run install "
                               "again with --claude-hooks.")
        elif found != 0:
            say("Claude Code", "not connected. Run install again to connect it.")
        elif _same_path(entry.get("command", ""), str(program_python(program))):
            say("Claude Code", "connected, for every project")
        elif is_chronicle(entry):
            say("Claude Code", "connected to another Chronicle program (%s). Run install again to connect this one."
                % entry.get("command", ""))
        else:
            say("Claude Code", "its tool server named %s is not Chronicle" % SERVER)
    if claude or claude_folder().is_dir():
        found, out = run([program_python(program), "-m", "parsica_chronicle", "claude", "status"])
        if "switched on" in out:
            say("Claude hooks", "from the Claude Code plugin, in every session")
        elif found == 0:
            say("Claude hooks", "in Claude Code's own settings, for every session")
        else:
            say("Claude hooks", "none for every session: the Claude Code plugin brings them where it runs. Without "
                                "the plugin, run install again with --claude-hooks.")
    project = kept_project(store)
    if project:
        found, out = run([program_python(program), "-m", "parsica_chronicle", "codex", "status", "--project", project])
        say("Codex", "connected, for the Codex sessions in %s" % project if found == 0
            else "not connected for the Codex sessions in %s. To connect them, run install again." % project)
    elif codex_folder().is_dir():                       # Codex is on this computer, or was
        found, out = run([program_python(program), "-m", "parsica_chronicle", "codex", "status"])
        say("Codex", "connected, for every Codex session" if found == 0
            else "not connected for every Codex session. To connect it, run install again with --codex.")
    if kept:
        words = ["Claude Code %s" % kept["claude"]] if "claude" in kept else []
        if "codex" in kept:
            words.append("Codex for every session" if kept["codex"] == "every"
                         else "Codex for the sessions in %s" % kept["codex"])
        say("Answers", "%s. Install keeps them." % ", ".join(words))
    return code


def cmd_remove(args):
    store = store_of(args)
    program = store / PROGRAM
    state, _found = program_state(program)
    # Claude Code's connection goes first: claude mcp get starts the tool server to try it, and Chronicle's bridge
    # starts the service when it is down, so the service is stopped after that and not before.
    say("Claude Code", disconnect_claude(program, store))
    if state == "working" and claude_hooks_written():
        code, out = run([program_python(program), "-m", "parsica_chronicle", "claude", "disconnect"])
        say("Claude hooks", out.strip().replace("Claude Code: ", "", 1) if code == 0
            else "left as they were: %s" % last_lines(out, 2))
    project = args.codex_project or kept_project(store)
    if state == "working" and (codex_folder().is_dir() or project):
        argv = [program_python(program), "-m", "parsica_chronicle", "codex", "disconnect"]
        if project:
            argv += ["--project", project]
        code, out = run(argv)
        say("Codex", out.strip().replace("Codex: ", "", 1) if code == 0 else "left as it was: %s" % last_lines(out, 2))
    if state == "working":                              # it says itself that the store was not touched
        kind = "cloud" if cloud_address(store) is not None else "local"
        code, out = run([program_python(program), "-m", "parsica_chronicle", kind, "remove", "--store", store])
        print(out.rstrip())
    else:
        say("Service", "there is no working Chronicle program in %s to stop it with" % program)
        say("Store", "%s was not touched." % store)
    if program.exists():
        say("Program", "%s is still there. It holds Chronicle's program and none of your data; delete it if you "
                       "want the space back." % program)
    say("Plugin", "its hooks do nothing now, until Chronicle is set up again. The plugin itself is removed with %s, "
                  "in a terminal, or in Codex with /plugins" % PLUGIN_REMOVE)
    return 0


def parser():
    top = argparse.ArgumentParser(prog="chronicle_setup.py",
                                  description="Set Parsica Chronicle up on this computer, from this copy of its code.")
    actions = top.add_subparsers(dest="action")
    actions.required = True
    store_help = "the store folder; default CHRONICLE_STORE_PATH, else %s in the home folder" % FOLDER
    p = actions.add_parser("install", help="install or update Chronicle, set it up, and connect Claude Code")
    p.add_argument("--token-store", choices=TOKEN_STORES, help="where the token is kept; file when left out")
    p.add_argument("--backups", choices=BACKUPS, help="how the store is backed up; rolling when left out")
    p.add_argument("--port", type=int, help="the port on this computer (default 24766)")
    p.add_argument("--no-login-start", action="store_true", help="do not start Chronicle when you log in")
    p.add_argument("--store", help=store_help)
    p.add_argument("--python", help="the Python 3.12 or newer to install Chronicle with; found when left out")
    claude = p.add_mutually_exclusive_group()
    claude.add_argument("--no-claude", action="store_true",
                        help="do not connect Claude Code; kept, so later installs leave it out too")
    claude.add_argument("--claude-hooks", action="store_true",
                        help="also write Chronicle's hooks into Claude Code's own settings, for a computer where "
                             "Claude Code has no Chronicle plugin (set up from Codex); none while the plugin is "
                             "installed and on. Kept, so later installs do the same")
    p.add_argument("--codex", action="store_true",
                   help="connect every Codex session too (chronicle codex connect); kept, so later installs do too")
    p.add_argument("--codex-project", metavar="FOLDER",
                   help="connect the Codex sessions of one project's folder, instead of every Codex session; kept "
                        "too")
    p.add_argument("--cloud", action="store_true",
                   help="connect to your Chronicle in the cloud instead of running one here: the program and the "
                        "connections, and then one line for you to run in your own terminal")
    p.add_argument("--host", choices=HOSTS,
                   help="where your Chronicle in the cloud runs, fly for Fly.io or render for Render: a cloud install "
                        "whose line for your own terminal carries it, and never asks where it runs")
    p.set_defaults(func=cmd_install)
    p = actions.add_parser("fly", help="whether Fly.io's own tool, fly, is on this computer, and the line Fly.io's "
                                       "documentation installs it with when it is not")
    p.set_defaults(func=cmd_fly)
    p = actions.add_parser("status", help="what is set up, and whether it runs")
    p.add_argument("--store", help=store_help)
    p.set_defaults(func=cmd_status)
    p = actions.add_parser("remove", help="stop it, and take the login entry and the connections away")
    p.add_argument("--store", help=store_help)
    p.add_argument("--codex-project", metavar="FOLDER",
                   help="the project folder Codex was connected for, when it is not the one install kept")
    p.set_defaults(func=cmd_remove)
    return top


def main(argv=None):
    args = parser().parse_args(argv)
    try:
        return args.func(args)
    except SetupError as exc:
        print("")
        print("Setup stopped: %s" % exc)
        return 1


if __name__ == "__main__":
    sys.exit(main())
