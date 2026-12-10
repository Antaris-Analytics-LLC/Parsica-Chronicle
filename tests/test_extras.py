"""The line a message gives for a package one of Chronicle's extras brings (extras.py): it names no package index,
since Chronicle is on none, and gives the Python that runs Chronicle and the copy of the code it was installed from.

It also holds what Chronicle installs by itself when a person picks a provider: the provider's own packages, by
their own names, with the versions this install's record lists, and never Chronicle.

Nothing here installs anything. A stand-in plays the record pip keeps of where a package was installed from, the
copies of the code are temporary folders, and a stand-in is in pip's place.
"""

import ast
import importlib.metadata
import io
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
import tomllib
import unittest
from pathlib import Path
from unittest import mock

import helpers
from parsica_chronicle import extras
from parsica_chronicle.providers import PROVIDERS

ROOT = Path(__file__).resolve().parent.parent
EXTRAS = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]["optional-dependencies"]
PROGRAMS = str(Path("/home/you/.chronicle/program/bin/python"))      # the program folder's Python, as this system
CONTAINERS = str(Path("/usr/local/bin/python"))                      # writes a path; and the container's


class Recorded:
    """Plays an installed package: what pip recorded of where it was installed from, or nothing."""

    def __init__(self, record):
        self.record = record

    def read_text(self, name):
        assert name == "direct_url.json"
        return self.record if self.record is None or isinstance(self.record, str) else json.dumps(self.record)


class ExtrasCase(unittest.TestCase):
    def setUp(self):
        self.home = Path(tempfile.mkdtemp(prefix="chronicle home "))      # a space in it, as a home folder may have
        self.addCleanup(shutil.rmtree, self.home, ignore_errors=True)
        self.copy = self.home / "Parsica-Chronicle"
        self.copy.mkdir()
        (self.copy / "pyproject.toml").write_text("[project]\n", encoding="utf-8")

    def installed(self, record, python=PROGRAMS):
        """As on an install whose record of where it came from is *record*, run by *python*."""
        found = mock.patch.object(importlib.metadata, "distribution", lambda name: Recorded(record))
        if record is LookupError:
            found = mock.patch.object(importlib.metadata, "distribution",
                                      side_effect=importlib.metadata.PackageNotFoundError("parsica-chronicle"))
        found.start()
        self.addCleanup(found.stop)
        running = mock.patch.object(sys, "executable", python)
        running.start()
        self.addCleanup(running.stop)

    def from_folder(self, folder, **dir_info):
        return {"url": folder.as_uri(), "dir_info": dir_info}


class CodeFolderTests(ExtrasCase):
    def test_it_is_the_folder_pip_recorded_spaces_and_all(self):
        self.installed(self.from_folder(self.copy))
        self.assertEqual(extras.code_folder(), (self.copy, False))

    def test_an_install_run_from_the_copy_as_it_is_edited_is_told_apart(self):
        self.installed(self.from_folder(self.copy, editable=True))
        self.assertEqual(extras.code_folder(), (self.copy, True))

    def test_a_copy_that_has_gone_or_is_no_longer_chronicles_code_is_not_named(self):
        (self.copy / "pyproject.toml").unlink()
        self.installed(self.from_folder(self.copy))
        self.assertEqual(extras.code_folder(), (None, False))
        shutil.rmtree(self.copy)
        self.assertEqual(extras.code_folder(), (None, False))

    def test_nothing_but_a_folder_on_this_computer_is_taken(self):
        for record in (None, "", "not json", "[]", "null", {}, {"url": 7}, {"url": "https://example.com/c.whl"},
                       {"url": "git+https://example.com/c.git", "vcs_info": {}},
                       {"url": "file://elsewhere.example/share/Parsica-Chronicle", "dir_info": {}},
                       {"url": self.copy.as_uri(), "dir_info": None}, LookupError):
            with self.subTest(record=record):
                self.installed(record)
                self.assertEqual(extras.code_folder(), (None, False))


class LineTests(ExtrasCase):
    def test_it_installs_the_extra_from_the_copy_with_the_python_that_runs_chronicle(self):
        self.installed(self.from_folder(self.copy))
        self.assertTrue(extras.installed())
        self.assertEqual(extras.install_line("anthropic"),
                         extras.typed([PROGRAMS, "-m", "pip", "install", f"{self.copy}[anthropic]"]))
        self.assertEqual(extras.not_installed("anthropic"),
                         "the anthropic package is not installed (it comes with Chronicle's anthropic extra, "
                         "installed from a copy of Chronicle's code: " + extras.install_line("anthropic") + ")")
        self.assertEqual(extras.not_installed("keyring", "keychain"),
                         "the keyring package is not installed (it comes with Chronicle's keychain extra, installed "
                         "from a copy of Chronicle's code: " + extras.install_line("keychain") + ")")

    def test_an_install_run_from_its_copy_stays_one(self):
        self.installed(self.from_folder(self.copy, editable=True))
        self.assertIn(" -m pip install -e ", extras.install_line("openai"))

    def test_with_no_copy_known_it_says_what_goes_in_its_place(self):
        """An install whose record names no folder, or whose copy has gone since."""
        shutil.rmtree(self.copy)
        for record in (None, self.from_folder(self.copy)):
            with self.subTest(record=record):
                self.installed(record)
                self.assertEqual(extras.install_line("bedrock"),
                                 extras.typed([PROGRAMS, "-m", "pip", "install", "FOLDER[bedrock]"])
                                 + ", with the folder of a copy of Chronicle's code in place of FOLDER")
                self.assertIn(extras.install_line("bedrock"), extras.how("bedrock"))

    def test_in_the_container_it_gives_no_line(self):
        """The container runs the code where it lies, and pip has no record of Chronicle there. A package added
        inside it would land beside the image's own, and be gone at the next deploy, so the message gives no line."""
        self.installed(LookupError, python=CONTAINERS)
        self.assertFalse(extras.installed())
        said = extras.how("bedrock")
        self.assertEqual(said, "it comes with Chronicle's bedrock extra, and this Chronicle was not installed with "
                               "pip: it runs its code where it lies, as the container does, with the packages it "
                               "was built with, which deploy/requirements.txt lists for the container")
        for never in ("pip install", "FOLDER", CONTAINERS):
            with self.subTest(never=never):
                self.assertNotIn(never, said)
        self.assertEqual(extras.not_installed("keyring", "keychain"),
                         "the keyring package is not installed (" + extras.how("keychain") + ")")
        dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8")
        self.assertIn("pip install --require-hashes -r deploy/requirements.txt", dockerfile)   # what the words say
        self.assertNotRegex(dockerfile, r"pip install[^\n]* \.")                             # never Chronicle itself

    def test_each_word_is_quoted_as_this_computers_shell_needs_it(self):
        spaced = ["/home/some one/.chronicle/program/bin/python", "-m", "pip", "install", "/home/some one/c[openai]"]
        self.assertEqual(extras.typed(spaced, windows=False), shlex.join(spaced))
        self.assertIn("'/home/some one/c[openai]'", extras.typed(spaced, windows=False))    # brackets too, for zsh
        plain = [r"C:\Users\you\.chronicle\program\Scripts\python.exe", "-m", "pip", "install",
                 r"C:\Users\you\Parsica-Chronicle[openai]"]
        self.assertEqual(extras.typed(plain, windows=True), subprocess.list2cmdline(plain))
        quoted = [r"C:\Users\Some One\.chronicle\program\Scripts\python.exe"] + plain[1:]
        self.assertEqual(extras.typed(quoted, windows=True), "& " + subprocess.list2cmdline(quoted))   # PowerShell's &

    def test_on_windows_each_word_is_quoted_as_powershell_reads_it(self):
        """PowerShell is what Windows opens as its terminal, and a home folder's name can hold any mark. A space, an
        apostrophe, a comma, a bracket or an ampersand ends a word there or starts something of PowerShell's own,
        so that word goes in double quotes. A dollar sign or a backquote is read inside those too, so that word goes
        in single quotes, where nothing is, with each single quote in it doubled."""
        tail = r"\.chronicle\program\Scripts\chronicle.exe"
        for home, quoted in ((r"C:\Users\O'Brien", '"C:\\Users\\O\'Brien' + tail + '"'),
                             (r"C:\Users\Smith,John", '"C:\\Users\\Smith,John' + tail + '"'),
                             (r"C:\Users\R&D (new)", '"C:\\Users\\R&D (new)' + tail + '"'),
                             (r"C:\Users\Ann $dev", "'C:\\Users\\Ann $dev" + tail + "'"),
                             (r"C:\Users\tick`s", "'C:\\Users\\tick`s" + tail + "'"),
                             (r"C:\Users\O'Brien $x", "'C:\\Users\\O''Brien $x" + tail + "'"),
                             ("C:\\Users\\Zo\u2019e $x", "'C:\\Users\\Zo\u2019\u2019e $x" + tail + "'")):
            with self.subTest(home=home):
                self.assertEqual(extras.quoted([home + tail], windows=True), quoted)
                self.assertEqual(extras.typed([home + tail, "local", "setup"], windows=True),
                                 "& " + quoted + " local setup")                # the call operator, for either quote
                inside = extras.typed(["chronicle", "backup", "--store", home], windows=True)
                self.assertEqual(inside, "chronicle backup --store " + extras.quoted([home], windows=True))
                self.assertNotEqual(extras.quoted([home], windows=True), home)  # never left bare
        for plain in ("C:\\Users\\Jos\u00e9" + tail, "--store", "-m", r"C:\Users\you\Parsica-Chronicle[openai]",
                      "https://chronicle-abcd.fly.dev"):
            self.assertEqual(extras.quoted([plain], windows=True), plain)       # a plain word stays as it is
        # The versions pip is handed: > and < would send PowerShell's output to a file, so the word is quoted.
        self.assertEqual(extras.quoted(["keyring>=25,<26", "@args", ""], windows=True), '"keyring>=25,<26" "@args" ""')
        for word in (r"C:\Program Files\Python313\python.exe", "C:\\My Folder\\", "two words", "tab\there"):
            self.assertEqual(extras.quoted([word], windows=True), subprocess.list2cmdline([word]))    # as it was
        self.assertEqual(extras.quoted(["C:\\My $Folder\\"], windows=True), "'C:\\My $Folder\\\\'")   # doubled there

    def test_the_windowless_python_is_never_the_one_named(self):
        """On Windows the service runs under pythonw.exe, which shows nothing of what pip says."""
        scripts = self.home / "program" / "Scripts"
        scripts.mkdir(parents=True)
        for name in ("pythonw.exe", "python.exe"):
            (scripts / name).write_bytes(b"")
        with mock.patch.object(sys, "executable", str(scripts / "pythonw.exe")):
            self.assertEqual(extras.python(), str(scripts / "python.exe"))
            (scripts / "python.exe").unlink()
            self.assertEqual(extras.python(), str(scripts / "pythonw.exe"))    # none beside it: as it is
        with mock.patch.object(sys, "executable", ""):
            self.assertEqual(extras.python(), "python")


def as_pip_records(listed):
    """pyproject.toml's extras as pip records them with an install: one line for each requirement of each extra."""
    return ["starlette>=1.0.1"] + [f"{requirement}; extra == '{extra}'" for extra, wanted in listed.items()
                                    for requirement in wanted]


def parts(requirement):
    """A requirement as its name and the set of its version bounds, whatever order they were written in."""
    name = extras._name(requirement)
    return name, frozenset(requirement[len(name):].replace(" ", "").split(","))


class RequirementTests(unittest.TestCase):
    """What an extra brings, read from this install's own record."""

    def recorded(self, listed):
        found = mock.patch.object(importlib.metadata, "requires", lambda name: listed)
        found.start()
        self.addCleanup(found.stop)

    def test_each_extra_brings_what_pyproject_lists_for_it(self):
        self.recorded(as_pip_records(EXTRAS))
        for extra in ("anthropic", "openai", "keychain", "bedrock"):
            with self.subTest(extra=extra):
                self.assertEqual([parts(found) for found in extras.requirements(extra)],
                                 [parts(listed) for listed in EXTRAS[extra]])
        self.assertEqual(extras.requirements("anthropic"), ["anthropic>=1.15,<2"])
        self.assertEqual(extras.requirements("no-such-extra"), [])

    def test_this_installs_own_record_reads_the_same(self):
        """The record of the install these tests run in, as pip wrote it, in its own order and its own quotes."""
        try:
            importlib.metadata.distribution(extras.PACKAGE)
        except importlib.metadata.PackageNotFoundError:
            self.skipTest("Chronicle is not installed with pip here")
        for extra in ("anthropic", "openai", "keychain", "bedrock"):
            with self.subTest(extra=extra):
                self.assertEqual(sorted(parts(found) for found in extras.requirements(extra)),
                                 sorted(parts(listed) for listed in EXTRAS[extra]))

    def test_nothing_but_a_package_by_its_name_and_its_versions_is_ever_taken(self):
        for line in ("anthropic @ https://example.com/anthropic.whl; extra == 'anthropic'",
                     "--index-url https://example.com; extra == 'anthropic'",
                     "anthropic>=1.15; python_version < '3' and extra == 'anthropic'",
                     "anthropic>=1.15 --pre; extra == 'anthropic'",
                     "anthropic[bedrock]>=1.15; extra == 'anthropic'",
                     "-e /somewhere; extra == 'anthropic'",
                     "anthropic>=1.15",                                         # no extra brings it
                     "anthropic>=1.15; extra == 'other'"):
            with self.subTest(line=line):
                self.recorded([line])
                self.assertEqual(extras.requirements("anthropic"), [])
        self.recorded(['anthropic <2, >=1.15 ; extra == "anthropic"', "plain; extra == 'anthropic'"])
        self.assertEqual(extras.requirements("anthropic"), ["anthropic<2,>=1.15", "plain"])

    def test_a_long_line_that_brings_nothing_is_read_at_once(self):
        """CodeQL's made-up line for this pattern: 0!* and then " !*" over and over. The pattern took the spaces
        between two versions two ways where no comma stood, so each " !*" more doubled the time it took to find
        that the line brings nothing, and 26 of them took about 20 seconds. It's read at once now."""
        self.recorded(["0!*" + " !*" * 26])
        started = time.perf_counter()
        self.assertEqual(extras.requirements("anthropic"), [])
        self.assertLess(time.perf_counter() - started, 1.0)

    def test_where_chronicle_was_not_installed_with_pip_nothing_is_listed(self):
        gone = mock.patch.object(importlib.metadata, "requires",
                                 side_effect=importlib.metadata.PackageNotFoundError(extras.PACKAGE))
        gone.start()
        self.addCleanup(gone.stop)
        self.assertEqual((extras.requirements("anthropic"), extras.missing("anthropic")), ([], []))
        self.recorded(None)                                                     # a record that lists nothing
        self.assertEqual(extras.requirements("anthropic"), [])

    def test_missing_is_what_is_not_installed_here(self):
        self.recorded(as_pip_records({"bedrock": ["anthropic>=1.15,<2", "boto3>=1.28.57,<2"]}))

        def distribution(name):
            if name == "boto3":
                raise importlib.metadata.PackageNotFoundError(name)
            return object()

        with mock.patch.object(importlib.metadata, "distribution", distribution):
            self.assertEqual(extras.missing("bedrock"), ["boto3>=1.28.57,<2"])


class InstallTests(unittest.TestCase):
    def test_no_test_installs_anything(self):
        self.assertIs(extras.PIP, helpers.no_install)
        with self.assertRaises(AssertionError):
            extras.install(["anthropic>=1.15,<2"])

    def test_pip_is_asked_for_the_packages_alone_with_the_python_that_runs_chronicle(self):
        asked = []

        def pip(argv, timeout):
            asked.append((argv, timeout))
            return 0, "Successfully installed anthropic-1.20.0\n"

        with mock.patch.object(extras, "PIP", pip), mock.patch.object(sys, "executable", PROGRAMS):
            self.assertEqual(extras.install(["anthropic>=1.15,<2", "boto3>=1.28.57,<2"]), (True, ""))
            self.assertEqual(extras.pip_line(["anthropic>=1.15,<2"]),
                             extras.typed([PROGRAMS, "-m", "pip", "install", "anthropic>=1.15,<2"]))
        self.assertEqual(asked, [([PROGRAMS, "-m", "pip", "install", "--disable-pip-version-check", "--no-input",
                                   "anthropic>=1.15,<2", "boto3>=1.28.57,<2"], extras.INSTALL_SECONDS)])
        self.assertNotIn("parsica", " ".join(asked[0][0]).lower())             # never Chronicle itself

    def test_a_pip_that_fails_gives_the_end_of_what_it_said(self):
        said = "\n".join(f"line {n}" for n in range(1, 11)) + "\n"
        with mock.patch.object(extras, "PIP", lambda argv, timeout: (1, said)):
            self.assertEqual(extras.install(["openai>=1.109.1,<4"]),
                             (False, "line 5\nline 6\nline 7\nline 8\nline 9\nline 10"))

    def test_a_pip_that_cannot_be_started_or_does_not_finish_is_a_failure_with_words(self):
        code, said = extras._run_pip([str(Path(tempfile.gettempdir()) / "no such python here"), "-m", "pip"], 5)
        self.assertEqual((code, said), (1, "it could not be started: FileNotFoundError"))
        code, said = extras._run_pip([sys.executable, "-c", "import time; time.sleep(30)"], 0.2)
        self.assertEqual((code, said), (1, "it did not finish in 0 seconds, so it was stopped"))
        code, said = extras._run_pip([sys.executable, "-c", "print('asked nothing'); raise SystemExit(3)"], 30)
        self.assertEqual((code, said.strip()), (3, "asked nothing"))


class NoIndexTests(unittest.TestCase):
    """Chronicle is on no package index, so nothing the program or the setup tool says tells a person to install it,
    or one of its extras, by a package's name."""

    def test_nothing_said_installs_chronicle_by_a_package_name(self):
        files = sorted((ROOT / "src" / "parsica_chronicle").glob("*.py")) + sorted((ROOT / "skills").glob("*/*.py"))
        looked = 0
        for path in files:
            for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
                text = node.value if isinstance(node, ast.Constant) and isinstance(node.value, str) else ""
                if isinstance(node, ast.JoinedStr):
                    text = "".join(part.value for part in node.values if isinstance(part, ast.Constant))
                looked += bool(text)
                with self.subTest(file=path.name, text=text[:60]):
                    # The package's name as what pip is asked for, not a folder that happens to be named after it.
                    self.assertNotRegex(text, r"""(?i)pip3? install (?:-[-\w]+ )*["']?parsica[-_]chronicle""")
                    self.assertNotIn("parsica-chronicle[", text)
        self.assertGreater(looked, 1000)
        for skill in sorted((ROOT / "skills").glob("*/SKILL.md")):
            self.assertNotIn("parsica-chronicle[", skill.read_text(encoding="utf-8"))

    def test_every_extra_a_message_names_is_one_the_package_has(self):
        for spec in PROVIDERS.values():
            with self.subTest(sdk=spec.sdk):
                self.assertIn(spec.sdk, EXTRAS)                      # each SDK's extra is named after its package
        for extra in ("bedrock", "keychain"):
            self.assertIn(extra, EXTRAS)
        for spec in PROVIDERS.values():                              # and the extra installed when one is picked
            with self.subTest(extra=spec.extra):
                self.assertIn(spec.extra, EXTRAS)
                self.assertEqual(spec.extra, "bedrock" if spec.name.startswith("bedrock") else spec.sdk)
        text = "".join((ROOT / "src" / "parsica_chronicle" / name).read_text(encoding="utf-8")
                       for name in ("llm.py", "keychain.py"))
        self.assertIn("extras.how('bedrock')", text)
        self.assertIn('extras.not_installed("keyring", "keychain")', text)


class ProgramTests(unittest.TestCase):
    """What a message writes for the program in a line it gives a person to type (extras.program): the bare word
    chronicle where this computer's PATH finds this install by it, and the program's full path where it does not,
    as after the setup tool's install, which keeps Chronicle in a program folder of its own."""

    def setUp(self):
        self.home = Path(tempfile.mkdtemp(prefix="chronicle home "))      # a space in it, as a home folder may have
        self.addCleanup(shutil.rmtree, self.home, ignore_errors=True)
        self.own = self.home / "program" / "bin" / "chronicle"
        self.own.parent.mkdir(parents=True)
        self.own.write_text("#!/bin/sh\n", encoding="utf-8")
        self.found = None                                                 # what the PATH finds for chronicle
        self.standing = extras.BARE                                       # what helpers.py put in for every test
        for patcher in (mock.patch.object(extras, "BARE", extras._found_by_its_name),     # the real answer, not the
                        mock.patch.object(extras, "WHICH", lambda name: self.found),       # tests' standing one
                        mock.patch.object(extras, "_own_command", lambda: self.own)):
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_the_bare_word_where_the_path_finds_this_install(self):
        self.found = str(self.own)
        self.assertEqual(extras.program_words(), ["chronicle"])
        self.assertEqual(extras.program(), "chronicle")

    def test_the_full_path_where_the_path_finds_no_chronicle(self):
        self.assertEqual(extras.program_words(), [str(self.own)])
        self.assertEqual(extras.program(), extras.typed([str(self.own)]))
        self.assertEqual(shlex.split(extras.typed([str(self.own)], windows=False)), [str(self.own)])   # one word

    def test_the_full_path_where_the_path_finds_another_install(self):
        other = self.home / "elsewhere" / "chronicle"
        other.parent.mkdir()
        other.write_text("#!/bin/sh\n", encoding="utf-8")
        self.found = str(other)
        self.assertEqual(extras.program_words(), [str(self.own)])

    def test_the_bare_word_where_this_install_has_no_command_of_its_own_and_the_path_has_one(self):
        """The container: the code runs where it lies, and its image puts a chronicle on the PATH."""
        self.found = str(self.home / "image" / "bin" / "chronicle")       # a whole path on every system: Windows
        self.assertTrue(os.path.isabs(self.found))                        # does not take /usr/local/bin for one
        with mock.patch.object(extras, "_own_command", lambda: None):
            self.assertEqual(extras.program_words(), ["chronicle"])

    def test_this_python_where_there_is_no_chronicle_command_at_all(self):
        with mock.patch.object(extras, "_own_command", lambda: None), \
                mock.patch.object(extras, "python", lambda: PROGRAMS):
            self.assertEqual(extras.program_words(), [PROGRAMS, "-m", "parsica_chronicle"])
            self.assertEqual(extras.program(), extras.typed([PROGRAMS, "-m", "parsica_chronicle"]))

    def test_on_windows_a_path_with_a_space_gets_powershells_call_operator(self):
        path = r"C:\Users\First Last\.chronicle\program\Scripts\chronicle.exe"
        self.assertEqual(extras.typed([path], windows=True), f'& "{path}"')
        self.assertEqual(extras.typed([r"C:\Users\you\.chronicle\program\Scripts\chronicle.exe"], windows=True),
                         r"C:\Users\you\.chronicle\program\Scripts\chronicle.exe")

    def test_a_chronicle_found_only_in_the_folder_a_command_is_run_from_does_not_count(self):
        """Windows looks in the folder a command is run from before the PATH, and PowerShell runs nothing it finds
        there by its bare name. A find that is no full path is one of those, so the line gets the full path."""
        self.found = os.path.join(os.curdir, "chronicle")
        with mock.patch.object(extras, "_same_file", lambda one, other: True):      # this install's own, even so
            self.assertEqual(extras.program_words(), [str(self.own)])

    def test_every_test_sees_the_bare_word_unless_it_says_otherwise(self):
        """helpers.py puts a standing answer in, so no test's sentences hang on where the tests are run."""
        self.assertIsNot(self.standing, extras._found_by_its_name)             # the stand-in, not the real look
        self.assertIs(self.standing(), True)
        self.assertIs(extras.BARE, extras._found_by_its_name)                  # here: this class asked for the real one
        for answer in (True, False):
            with mock.patch.object(extras, "BARE", lambda answer=answer: answer):
                self.assertEqual(extras.program_words() == ["chronicle"], answer)


class OwnCommandTests(unittest.TestCase):
    """Which file is this install's own chronicle command: the one its record lists, else the one beside the Python
    that runs Chronicle."""

    def setUp(self):
        self.home = Path(tempfile.mkdtemp(prefix="chronicle-home-"))
        self.addCleanup(shutil.rmtree, self.home, ignore_errors=True)
        self.bin = self.home / "program" / ("Scripts" if os.name == "nt" else "bin")
        self.bin.mkdir(parents=True)
        self.name = "chronicle.exe" if os.name == "nt" else "chronicle"

    def recorded(self, *files):
        class Listed:
            def __init__(self, path):
                self.path, self.name, self.parent = path, path.name, path.parent

            def locate(self):
                return self.path

        return mock.patch.object(importlib.metadata, "distribution",
                                 lambda name: mock.Mock(files=[Listed(path) for path in files]))

    def test_the_command_the_install_recorded(self):
        command = self.bin / self.name
        command.write_text("", encoding="utf-8")
        module = self.home / "program" / "lib" / "parsica_chronicle" / "chronicle"      # the name alone is not enough
        module.parent.mkdir(parents=True)
        module.write_text("", encoding="utf-8")
        with self.recorded(module, self.bin / ".." / self.bin.name / self.name):
            self.assertEqual(extras._own_command(), command)                            # and the path is tidied

    def test_the_command_beside_the_python_where_no_record_lists_one(self):
        command = self.bin / self.name
        command.write_text("", encoding="utf-8")
        missing = mock.patch.object(importlib.metadata, "distribution",
                                    side_effect=importlib.metadata.PackageNotFoundError("parsica-chronicle"))
        with missing, mock.patch.object(extras, "python", lambda: str(self.bin / "python")):
            self.assertEqual(extras._own_command(), command)
        with self.recorded(), mock.patch.object(extras, "python", lambda: str(self.home / "python")):
            self.assertIsNone(extras._own_command())                                    # none there either


COMMANDS = ("serve|import|stats|enrich|rebuild|archive|links|token|oauth|jobs|redo|reread|dedup|settings|provider|"
            "model|fallbacks|effort|address|price|copies|key|local|mcp|hook|backup|restore|codex|claude|clients|cloud")
BARE_COMMAND = re.compile(r"(?<![\w./\\-])chronicle\s+(?=(?:" + COMMANDS + r")\b)")
# The strings that name a chronicle command and are not lines for a person to type on this computer: the name a
# help page gives a command, a comment written into a file to say which command wrote it, one line of the log, and
# a comment inside the store's own SQL.
NOT_FOR_TYPING = ("made by chronicle cloud setup from", "written by chronicle codex connect",
                  "stopping: chronicle local stop asked for it", "-- (chronicle reread queues it)")
NAMES_OF_COMMANDS = ("chronicle hook",)                 # a string that is one of these and nothing more


class EveryMessageTests(unittest.TestCase):
    """No message in the program writes a bare chronicle before a command's name: each asks extras.program, so the
    line works where the PATH does not find chronicle. Docstrings and comments are not messages."""

    def bare_commands(self, path):
        """Each string in the file that names a command by the bare word. A string is read whole, as Python joins
        its pieces: side by side on one line or over several, added with +, or an f-string's own words around what
        it fills in. So a message cannot hide the two words on either side of a line's end."""
        source = path.read_text(encoding="utf-8")
        tree = ast.parse(source)
        lines = source.splitlines()
        docstrings = set()
        for node in ast.walk(tree):
            body = getattr(node, "body", None)
            if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)) and body \
                    and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant) \
                    and isinstance(body[0].value.value, str):
                docstrings.add(id(body[0].value))

        def words(node):
            """A string's own words, with a mark where a value is filled in. None for what is not a string."""
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                return node.value
            if isinstance(node, ast.JoinedStr):
                return "".join(part.value if isinstance(part, ast.Constant) else "\0" for part in node.values)
            if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
                left, right = words(node.left), words(node.right)
                if left is not None or right is not None:
                    return ("\0" if left is None else left) + ("\0" if right is None else right)
            return None

        found = []

        def look(node):
            if id(node) in docstrings:
                return
            text = words(node)
            if text is None:
                for child in ast.iter_child_nodes(node):
                    look(child)
                return
            if BARE_COMMAND.search(text) and text not in NAMES_OF_COMMANDS \
                    and not any(known in text for known in NOT_FOR_TYPING):
                found.append(f"{path.name}:{node.lineno}: {lines[node.lineno - 1].strip()}")
            inside = [node]                                 # what the string fills in may hold strings of its own
            while inside:
                part = inside.pop()
                if isinstance(part, ast.JoinedStr):
                    for value in part.values:
                        if isinstance(value, ast.FormattedValue):
                            look(value.value)
                elif isinstance(part, ast.BinOp):
                    for side in (part.left, part.right):
                        if words(side) is None:
                            look(side)
                        else:
                            inside.append(side)

        look(tree)
        return sorted(found, key=lambda line: int(line.split(":")[1]))

    def test_no_message_names_a_command_by_the_bare_word(self):
        package = ROOT / "src" / "parsica_chronicle"
        found = [line for path in sorted(package.rglob("*.py")) for line in self.bare_commands(path)]
        self.assertEqual(found, [], "write these with extras.program(), or local.command_line")

    def test_the_commands_looked_for_are_the_programs_own(self):
        from contextlib import redirect_stdout

        from parsica_chronicle.__main__ import main

        said = io.StringIO()
        with redirect_stdout(said), self.assertRaises(SystemExit):
            main(["--help"])
        choices = re.search(r"\{([a-z,]+)\}", said.getvalue()).group(1).split(",")
        self.assertEqual(set(COMMANDS.split("|")), set(choices))

    def test_the_look_finds_a_bare_command_and_passes_one_written_with_program(self):
        folder = Path(tempfile.mkdtemp(prefix="chronicle-look-"))
        self.addCleanup(shutil.rmtree, folder, ignore_errors=True)
        sample = folder / "sample.py"
        sample.write_text('"""chronicle local setup, in a docstring."""\n'                     # 1
                          'from x import program\n'
                          'A = "run chronicle local setup"\n'                                  # 3: found
                          'B = f"run {program()} local setup"\n'
                          'C = f"in {A}: chronicle backup"\n'                                  # 5: found
                          '# chronicle restore NAME, in a comment\n'
                          'D = "a tool server named chronicle that is not Chronicle"\n'
                          'E = ("to see it, run chronicle "\n'                                 # 8: found, on two lines
                          '     "local status")\n'
                          'F = "run chronicle\\nlocal setup"\n'                               # 10: found, a line's end
                          'G = "run chronicle " + "cloud setup " + A\n'                        # 11: found, added
                          'H = (f"at {A}, run chronicle "\n'                                   # 12: found, either kind
                          '     "codex connect")\n'
                          'I = print(f"{program()} key, since {"chronicle token" if A else B}")\n'   # 14: found, inside
                          'J = dict(prog="chronicle hook")\n'
                          'K = f"{program()} local stop, then " + f"{program()} local start"\n', encoding="utf-8")
        self.assertEqual([line.split(":")[1] for line in self.bare_commands(sample)],
                         ["3", "5", "8", "10", "11", "12", "14"])

if __name__ == "__main__":
    unittest.main()
