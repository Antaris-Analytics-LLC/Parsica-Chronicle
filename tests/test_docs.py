"""The README and the documents beside it in docs/: every link between them reaches a file that is there and a
heading in it, and the index, docs/index.md, which the README links, names every document and every section of each.
Each section that chronicle's messages and the setup skill send a person to is a heading of the document they name.
The section cloud setup names for Render's steps, and each one the comments in fly.toml, render.yaml and the
Dockerfile name, holds words from the steps they mean. Each line of the testers' guide that runs the setup tool with
python3 says what to type on Windows. The README's version line names the package's version, and says it is a beta
while it is one. Nothing is fetched: links to other sites are left to their sites."""

from __future__ import annotations

import ast
import io
import re
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

import parsica_chronicle
from parsica_chronicle import remote

ROOT = Path(__file__).resolve().parent.parent
FILES = [ROOT / "README.md"] + sorted((ROOT / "docs").glob("*.md"))
LINK = re.compile(r"\]\(([^)\s]+)\)")                       # the target of [text](target), its text on any line
INDEX = ROOT / "docs" / "index.md"                         # the index of every document, which the README links
UNINDEXED = "<!-- not indexed -->"         # a document in docs/ whose first line is this is not one of the index's


def outside_code(path: Path) -> str:
    """A Markdown file's text with its fenced code blocks taken out, so that nothing in them is read as a link or a
    heading."""
    kept, fenced = [], False
    for line in path.read_text(encoding="utf-8").split("\n"):
        if line.lstrip().startswith("```"):
            fenced = not fenced
            continue
        if not fenced:
            kept.append(line)
    return "\n".join(kept)


def headings(path: Path) -> list[tuple[int, str, str]]:
    """Each heading of a Markdown file: its level, its text, and the anchor GitHub gives it (lowercase, every
    character but a letter, a digit, a space, a hyphen or an underscore taken out, spaces as hyphens, and a repeat
    numbered from 1)."""
    found, seen = [], {}
    for line in outside_code(path).split("\n"):
        heading = re.match(r"^(#{1,6}) (.+?)\s*$", line)
        if heading:
            slug = re.sub(r"[^\w\- ]", "", heading.group(2).strip().lower()).replace(" ", "-")
            count = seen.get(slug, 0)
            seen[slug] = count + 1
            found.append((len(heading.group(1)), heading.group(2), slug if count == 0 else f"{slug}-{count}"))
    return found


class LinkTests(unittest.TestCase):
    def test_every_link_between_the_documents_reaches_a_file_and_a_heading_in_it(self):
        checked = 0
        for path in FILES:
            for target in LINK.findall(outside_code(path)):
                if re.match(r"^[a-z]+:", target):                  # another site's address: its own to keep
                    continue
                name, _, anchor = target.partition("#")
                reached = (path.parent / name).resolve() if name else path
                with self.subTest(file=path.name, link=target):
                    self.assertTrue(reached.is_file(), f"{path.name} links to {name}, which is not there")
                    if anchor:
                        self.assertIn(anchor, [slug for _level, _text, slug in headings(reached)])
                checked += 1
        self.assertGreater(checked, 100)              # 160 today: the index, the short lines and the links in the text

    def test_the_index_names_every_document_and_every_section_of_each(self):
        self.assertIn("](docs/index.md)", (ROOT / "README.md").read_text(encoding="utf-8"))
        index = INDEX.read_text(encoding="utf-8")
        for path in FILES[1:]:
            if path == INDEX or path.read_text(encoding="utf-8").split("\n", 1)[0].strip() == UNINDEXED:
                continue
            name = path.name                                    # the index is in docs/, beside each document
            with self.subTest(document=name):
                self.assertIn(f"]({name})", index)
            for level, text, slug in headings(path):
                if level in (2, 3):
                    with self.subTest(document=name, section=text):
                        self.assertIn(f"[{text}]({name}#{slug})", index)



# The program's own text and the setup skill: where a person is sent to a section of a document by its name.
SOURCES = sorted((ROOT / "src" / "parsica_chronicle").glob("*.py")) + sorted((ROOT / "skills").glob("*/*.py"))
SKILLS = sorted((ROOT / "skills").glob("*/SKILL.md"))
NAMED = re.compile(r"docs/([\w-]+\.md)")                     # a document, by its path in the repository
QUOTED = re.compile(r'"([^"]{2,80})"')                         # a name in quotes
SENTENCE = re.compile(r"(?<=[.!?])\s+(?=[A-Z\"(])")            # where one sentence ends and the next begins


def section(path: Path, name: str) -> str:
    """The text under the heading *name* of a Markdown file, up to the next heading of its level or above, on one
    line. A line of a fenced code block is never read as a heading."""
    lines, fenced, level, kept = path.read_text(encoding="utf-8").split("\n"), False, None, []
    for line in lines:
        if line.lstrip().startswith("```"):
            fenced = not fenced
        heading = None if fenced else re.match(r"^(#{1,6}) (.+?)\s*$", line)
        if level is None:
            if heading and heading.group(2) == name:
                level = len(heading.group(1))
        elif heading and len(heading.group(1)) <= level:
            break
        else:
            kept.append(line)
    if level is None:
        raise AssertionError(f"{path.name} has no heading {name!r}")
    return " ".join(" ".join(kept).split())


def strings(path: Path) -> list[str]:
    """Every piece of text a Python file holds as a string: what it prints and raises, its help, its docstrings."""
    found = []
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            found.append(node.value)
        elif isinstance(node, ast.JoinedStr):                # an f-string: its words, without what it fills in
            found.append("".join(part.value for part in node.values if isinstance(part, ast.Constant)))
    return found


def named_sections(text: str) -> list[tuple[list[str], str]]:
    """Each name a sentence quotes beside a document it names: the documents, and the name."""
    found = []
    for sentence in SENTENCE.split(" ".join(text.split())):
        documents = NAMED.findall(sentence)
        found += [(documents, name) for name in QUOTED.findall(sentence)] if documents else []
    return found


class SectionNameTests(unittest.TestCase):
    def test_each_section_a_message_or_the_setup_skill_names_is_a_heading_of_its_document(self):
        """The finding of the README split's review: chronicle prints the names of four sections, each with the
        document it is in, and nothing tied the two. A heading renamed, or a section moved to another document,
        fails here."""
        checked = set()
        for path in SOURCES + SKILLS:
            texts = strings(path) if path.suffix == ".py" else [path.read_text(encoding="utf-8")]
            for text in texts:
                for documents, name in named_sections(text):
                    titles = {title for document in documents for _level, title, _slug in headings(ROOT / "docs" /
                                                                                                    document)}
                    with self.subTest(file=path.name, section=name):
                        self.assertIn(name, titles)
                    checked.add((path.name, name))
        self.assertGreater(len(checked), 5)   # 10 today: 7 in the program's modules, 3 in the skill

    def test_the_sections_setup_and_the_config_files_point_to_hold_the_steps(self):
        """Cloud setup prints Render's steps with the section that walks through them, and the comments at the top of
        fly.toml, render.yaml and the Dockerfile name the sections that have theirs. docs/cloud.md keeps sections that
        no longer hold those steps and point on to other pages, so a heading of the right name alone would pass there:
        the section each one names holds words from the steps it means, and for Render, words that setup prints."""
        out = io.StringIO()
        with mock.patch.object(remote, "release_repository", return_value=None), redirect_stdout(out):
            remote._host_steps()
        render = re.search(r'"([^"]+)" in docs/([\w-]+\.md) walks through', out.getvalue())
        self.assertIsNotNone(render, "cloud setup's Render steps name no section of a document")
        # what setup prints for each of Render's steps: its button, Live, the token, Auto Sync
        render_steps = ("Deploy Blueprint", "says Live", "CHRONICLE_TOKENS", "Auto Sync")
        for said in render_steps:
            with self.subTest(printed=said):
                self.assertIn(said, out.getvalue())
        pointers = [("cloud setup", render.group(2), render.group(1), render_steps)]
        # what each section a comment names has to hold, in the order the comment names them
        wanted = {"fly.toml": [('"Make a new one?"', "a name and a region")],   # what setup asks, then asks for
                  "render.yaml": [("Deploy to Render", "Deploy Blueprint"),       # the button in the README
                                  ("empty repository", "git push", "Deploy Blueprint")],  # a copy, by New Blueprint
                  "Dockerfile": [("docker volume create", "chronicle token", "CHRONICLE_HOST")]}  # after build, run
        for name, steps in wanted.items():
            lines = (ROOT / name).read_text(encoding="utf-8").split("\n")
            comment = " ".join(line.lstrip("#").strip() for line in lines if line.startswith("#"))
            named = re.findall(r'docs/([\w-]+\.md), under "([^"]+)"', comment)
            self.assertEqual(len(named), len(steps), f"the sections {name}'s comment names: {named}")
            pointers += [(name, document, heading, words) for (document, heading), words in zip(named, steps)]
        for source, document, heading, words in pointers:
            held = section(ROOT / "docs" / document, heading)
            for said in words:
                with self.subTest(source=source, document=document, section=heading, said=said):
                    self.assertIn(said, held)


class TestersGuideTests(unittest.TestCase):
    def test_each_line_that_runs_the_setup_tool_says_what_to_type_on_windows(self):
        """Remove once gave `python3` with no word for Windows, where both lines for `status` had one. Each place the
        guide runs the setup tool with python3 is followed, within a line or two, by what to type in its place on
        Windows."""
        guide = (ROOT / "docs" / "testers.md").read_text(encoding="utf-8")
        places = [found.start() for found in re.finditer(r"python3 skills/setup/chronicle_setup\.py", guide)]
        self.assertGreaterEqual(len(places), 3)       # 3 today: the two lines for status, and Remove's
        for place in places:
            with self.subTest(line=guide.count("\n", 0, place) + 1):
                self.assertIn("On Windows, `python` or `py -3` in place of `python3`.",
                              " ".join(guide[place:place + 200].split()))


class VersionLineTests(unittest.TestCase):
    def test_the_readme_names_the_version_and_says_beta_while_it_is_one(self):
        """Nothing held the README's version line to the package: a version raised, or a beta ended, with the README
        left as it was, passed every test. The line names the package's version, and says "a beta" exactly while
        that version is one (1.0.0b1 is; 1.0.0 is not)."""
        lines = [line for line in (ROOT / "README.md").read_text(encoding="utf-8").split("\n")
                 if line.startswith("Version: ")]
        self.assertEqual(len(lines), 1)
        named = re.match(r"Version: `([^`]+)`", lines[0])
        self.assertIsNotNone(named, lines[0])
        self.assertEqual(named.group(1), parsica_chronicle.__version__)
        beta = re.fullmatch(r"\d+(?:\.\d+)*b\d+", parsica_chronicle.__version__) is not None
        self.assertEqual("a beta" in lines[0], beta, lines[0])


if __name__ == "__main__":
    unittest.main()
