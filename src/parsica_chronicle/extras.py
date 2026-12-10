"""How a package that one of Chronicle's extras brings is installed: by the message that finds it missing, and
by Chronicle itself when a person picks a provider or saves a key.

Chronicle is installed from a copy of its code, by the setup skill's tool (skills/setup/chronicle_setup.py) or by
hand, and it is on no package index. So the line a message gives names no package by an index's name. It gives the
Python that runs Chronicle, by its full path, since the setup tool keeps Chronicle in a Python of its own in the
program folder, and the copy of the code Chronicle was installed from, when the install recorded it and it is still
there:

    /home/you/.chronicle/program/bin/python -m pip install '/home/you/Parsica-Chronicle[anthropic]'

Where the copy is not recorded, or has gone, the line has FOLDER in its place and says so. pip installs Chronicle
itself again from the copy as it is now, as the setup tool's own install does, so a copy that changed since brings
its changes with it.

The container is not installed this way. It runs the code where it lies (Dockerfile), with the packages its image was
built with, and a package added inside it would be gone at the next deploy. So there the message gives no line, and
says that instead.

The extras themselves are pyproject.toml's: anthropic, openai, keychain and bedrock. The packages they bring are
other projects' own, and do come from the Python Package Index.

When a person picks a provider (chronicle provider NAME), Chronicle installs what reaches it by itself (install
below), so that nobody has a line to type. It installs the provider's own packages alone, by their own names, into
the Python that runs Chronicle, with the versions this install's own record lists for the extra (requirements). It
never installs Chronicle again, so it needs no copy of the code. Where Chronicle was not installed with pip, as in
the container, it installs nothing, and the message says what the container runs with.

When a person saves a key (chronicle key), Chronicle installs the keyring package the same way, before it asks for
the key: it is what reaches the computer's keychain (keychain.py).

The same care goes into every chronicle command a message gives a person to type (program): the bare word where
this computer's PATH finds this install by it, and the program's full path where it does not.
"""

from __future__ import annotations

import importlib
import importlib.metadata
import json
import os
import re
import shutil
import subprocess
import sys
import urllib.parse
import urllib.request
from pathlib import Path

PACKAGE = "parsica-chronicle"       # the installed package's own name, asked only for where it was installed from
NO_COPY = "FOLDER"                  # what stands in the line for a copy of the code that is not recorded
INSTALL_SECONDS = 600               # what pip is given to install a provider's packages
COMMAND = "chronicle"               # the program's own command, as pip puts it in place and a person types it
WHICH = shutil.which                # how a command is looked for on this computer's PATH; a test puts its own in
# One line of what pip recorded of this install's requirements, when an extra brings it: another project's package
# by its own name, the versions taken, and the extra. Nothing else is ever handed to pip.
_BROUGHT = re.compile(r"""([A-Za-z0-9][A-Za-z0-9._-]*)\s*((?:[<>=!~]=?\s*[A-Za-z0-9.*]+\s*(?:,\s*)?)*);"""
                      r"""\s*extra\s*==\s*["']([A-Za-z0-9._-]+)["']\s*""")


def code_folder() -> tuple[Path | None, bool]:
    """The copy of Chronicle's code this install came from, as pip recorded it at the install (direct_url.json), and
    whether it was installed to be run from that copy as it is edited (pip install -e). None when no folder on this
    computer is recorded, or when the folder no longer holds Chronicle's code."""
    try:
        recorded = json.loads(importlib.metadata.distribution(PACKAGE).read_text("direct_url.json") or "null")
        url, editable = recorded["url"], bool(recorded.get("dir_info", {}).get("editable"))
        parts = urllib.parse.urlsplit(url)
        if parts.scheme != "file" or parts.netloc not in ("", "localhost"):
            return None, False
        folder = Path(urllib.request.url2pathname(parts.path))
        return (folder, editable) if (folder / "pyproject.toml").is_file() else (None, False)
    except (importlib.metadata.PackageNotFoundError, ValueError, TypeError, KeyError, AttributeError, OSError):
        return None, False


def installed() -> bool:
    """Whether Chronicle was installed with pip, as the setup tool and a person by hand install it. The container
    does not: it runs the code where it lies, and pip has no record of Chronicle there."""
    try:
        importlib.metadata.distribution(PACKAGE)
    except importlib.metadata.PackageNotFoundError:
        return False
    return True


def python() -> str:
    """The Python that runs Chronicle, by its full path. On Windows the service runs under the windowless Python,
    which shows nothing of what pip says, so the one beside it with a console is named in its place."""
    running = Path(sys.executable or "python")
    if running.name.lower() == "pythonw.exe" and running.with_name("python.exe").exists():
        running = running.with_name("python.exe")
    return str(running)


# What PowerShell reads as one plain word wherever it stands in a line: letters, digits and the marks a path or an
# option is made of. Anything else in a word, a space or an apostrophe or a comma, and the word is quoted.
_PLAIN = re.compile(r"[\w\\/:.\-~=+%\[\]@]+")
_SINGLE = "'\u2018\u2019\u201a\u201b"          # every mark PowerShell takes for a single quote
_DOUBLE = '"\u201c\u201d\u201e'                # and for a double one


def _powershell(word: str) -> str:
    """One word of a line as PowerShell needs it. A plain word stays as it is. A word with a space or another mark
    of PowerShell's own goes in double quotes, as Windows programs read their command line. Inside those, a dollar
    sign or a backquote would still be read as PowerShell's, so a word with one goes in single quotes, where
    nothing is, with each single quote in it doubled."""
    if _PLAIN.fullmatch(word) and not word.startswith("@"):
        return word
    # A backslash at the end of a quoted word would take the closing quote with it on its way to the program, so
    # each one there is doubled, as Windows programs read their command line.
    ending = "\\" * (len(word) - len(word.rstrip("\\")))
    if any(mark in word for mark in "$`" + _DOUBLE):
        return "'" + "".join(mark * 2 if mark in _SINGLE else mark for mark in word) + ending + "'"
    return '"' + word + ending + '"'


def quoted(words: list[str], windows: bool | None = None) -> str:
    """Words as a person types them inside a line, each quoted where this computer's shell needs it: a POSIX shell,
    or on Windows PowerShell, which Windows opens as its terminal."""
    on_windows = os.name == "nt" if windows is None else windows
    if on_windows:
        return " ".join(_powershell(word) for word in words)
    import shlex

    return shlex.join(words)


def typed(words: list[str], windows: bool | None = None) -> str:
    """A command as a person types it, each word quoted where this computer's shell needs it (quoted). In
    PowerShell a line that begins with a quoted path is read as text and not run, so such a line has PowerShell's
    call operator, & and a space, in front."""
    on_windows = os.name == "nt" if windows is None else windows
    line = quoted(words, windows)
    return "& " + line if on_windows and line[:1] in ('"', "'") else line


def _own_command() -> Path | None:
    """The chronicle command of this very install: the file pip put in place for it, as the install's own record
    lists it, or else the one beside the Python that runs Chronicle, as the container's is. None where there is
    none, as when the code is run where it lies with no install at all."""
    names = (COMMAND, COMMAND + ".exe")
    try:
        files = importlib.metadata.distribution(PACKAGE).files or []
    except importlib.metadata.PackageNotFoundError:
        files = []
    for file in files:
        if file.name.lower() in names and file.parent.name.lower() in ("bin", "scripts"):
            path = Path(os.path.normpath(str(file.locate())))
            if path.is_file():
                return path
    beside = Path(python()).parent / (COMMAND + ".exe" if os.name == "nt" else COMMAND)
    return beside if beside.is_file() else None


def _same_file(one: str | Path, other: str | Path) -> bool:
    try:
        return os.path.samefile(one, other)
    except OSError:
        return os.path.normcase(os.path.realpath(one)) == os.path.normcase(os.path.realpath(other))


def _found_by_its_name() -> bool:
    """Whether this computer's PATH finds this very program by the bare word chronicle: a chronicle is found, and
    it is this install's own, or this install has none of its own to tell it from."""
    found = WHICH(COMMAND)
    if not found or not os.path.isabs(found):       # found in the folder a command happens to be run from: not the PATH
        return False
    own = _own_command()
    return own is None or _same_file(found, own)


BARE = _found_by_its_name           # asked each time a message names the program; a test puts its own answer in


def program_words() -> list[str]:
    """The words that run this program on this computer, for a line a message gives a person to type. The bare word
    chronicle where this computer's PATH finds this very program by it, so the line stays short. Where the PATH
    finds none, or another install's, the program's full path: the setup tool keeps Chronicle in a program folder of
    its own, and a bare chronicle is not found there. Where no chronicle command was put in place at all and the
    PATH has none either, this Python by its full path, with -m parsica_chronicle."""
    if BARE():
        return [COMMAND]
    own = _own_command()
    if own is not None:
        return [str(own)]
    return [python(), "-m", "parsica_chronicle"]


def program() -> str:
    """program_words as one piece of a line, quoted where this computer's shell needs it: what a message writes in
    front of a command's own words, as in program() + " local setup"."""
    return typed(program_words())


def install_line(extra: str) -> str:
    """The line that installs one of Chronicle's extras into the Python that runs Chronicle, from the copy of the
    code it was installed from; with FOLDER for the copy, and words that say so, where none is known."""
    folder, editable = code_folder()
    words = [python(), "-m", "pip", "install"] + (["-e"] if editable else []) + [f"{folder or NO_COPY}[{extra}]"]
    if folder is None:
        return typed(words) + f", with the folder of a copy of Chronicle's code in place of {NO_COPY}"
    return typed(words)


def requirements(extra: str) -> list[str]:
    """What one of Chronicle's extras brings, as this install's own record lists it: each another project's package
    by its own name, with the versions Chronicle takes, such as anthropic<2,>=1.15. Empty where Chronicle was not
    installed with pip, as in the container, and for an extra the record does not list."""
    try:
        listed = importlib.metadata.requires(PACKAGE) or []
    except importlib.metadata.PackageNotFoundError:
        return []
    found = (_BROUGHT.fullmatch(line.strip()) for line in listed)
    return [match.group(1) + "".join(match.group(2).split()) for match in found if match and match.group(3) == extra]


def _name(requirement: str) -> str:
    return re.match(r"[A-Za-z0-9][A-Za-z0-9._-]*", requirement).group(0)


def missing(extra: str) -> list[str]:
    """Those of an extra's requirements whose package is not installed in the Python that runs Chronicle."""
    out = []
    for requirement in requirements(extra):
        try:
            importlib.metadata.distribution(_name(requirement))
        except importlib.metadata.PackageNotFoundError:
            out.append(requirement)
    return out


def _run_pip(argv: list[str], timeout: float) -> tuple[int, str]:
    """Run pip and return its exit code and everything it said. It is never asked anything."""
    try:
        done = subprocess.run(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                              text=True, encoding="utf-8", errors="replace", timeout=timeout)
    except subprocess.TimeoutExpired:
        return 1, f"it did not finish in {int(timeout)} seconds, so it was stopped"
    except OSError as exc:
        return 1, f"it could not be started: {type(exc).__name__}"
    return done.returncode, done.stdout or ""


PIP = _run_pip                      # what runs pip. The tests put a stand-in here: no test installs anything


def pip_line(wanted: list[str]) -> str:
    """The line that installs these requirements into the Python that runs Chronicle, as a person types it."""
    return typed([python(), "-m", "pip", "install", *wanted])


def install(wanted: list[str]) -> tuple[bool, str]:
    """Install these requirements, each another project's package, into the Python that runs Chronicle. Returns
    whether pip said it worked, and the end of what it said when it did not."""
    code, said = PIP([python(), "-m", "pip", "install", "--disable-pip-version-check", "--no-input", *wanted],
                     INSTALL_SECONDS)
    importlib.invalidate_caches()               # so this run sees what was just installed
    return code == 0, "" if code == 0 else "\n".join(said.strip().splitlines()[-6:])


def how(extra: str) -> str:
    """How a missing package is installed, for the brackets of a message: the extra that brings it, and its line.
    Where Chronicle was not installed with pip, as in the container, no line: what it runs with instead."""
    if not installed():
        return (f"it comes with Chronicle's {extra} extra, and this Chronicle was not installed with pip: it runs its "
                "code where it lies, as the container does, with the packages it was built with, which "
                "deploy/requirements.txt lists for the container")
    return f"it comes with Chronicle's {extra} extra, installed from a copy of Chronicle's code: {install_line(extra)}"


def not_installed(package: str, extra: str | None = None) -> str:
    """What a missing package is told as. Each provider's SDK is an extra named after its package, so that a
    Chronicle that calls no model installs none."""
    return f"the {package} package is not installed ({how(extra or package)})"
