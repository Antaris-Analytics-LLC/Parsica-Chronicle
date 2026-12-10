"""Checks on the repository tree that every pull request has to pass. No model, no network.

    python tools/check_tree.py

1. Only expected files. Every tracked file has to match one of the patterns in ALLOWED. A database, a settings
   file, a data file or a stray document does not, and fails the check.
2. Nothing shaped like a credential. The service's own credential gate (parsica_chronicle.gates) is run over
   every tracked file. A line may match only where EXPECTED says so: the gate's own pattern definitions, and
   test fixtures, which are assembled from parts or are keyword arguments the broad password rule also catches.
3. No ids from a real store. A record or journal id (r_ or j_ and ten hex digits) may appear only when it is one
   of the made-up ids in FIXTURE_IDS.
4. The one kind of file that is not text, the pages' fonts, is what it says: each starts as a WOFF2 font does.
   Every other file is read as text and checked as above.
5. Every file the package ships under src/parsica_chronicle/static/ is the file PROVENANCE.md records for it: the
   table there gives each one's SHA-256, where it came from and its version. A file that is empty, differs from
   its line or has no line fails, and so does a line for a file the tree does not hold.

It exits 0 when all five hold and 1 otherwise, naming each file and line. It never prints the text that matched.
"""

from __future__ import annotations

import hashlib
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from parsica_chronicle.gates import CREDENTIAL_PATTERNS  # noqa: E402

# Paths a tracked file may have. A * stands for any run of characters within one path segment.
ALLOWED = (
    "LICENSE", "NOTICE", "README.md", "PROVENANCE.md", "pyproject.toml", ".gitignore", ".gitattributes",
    "docs/*.md",                                        # the README's documents
    ".github/workflows/*.yml",
    "Dockerfile", ".dockerignore",                      # the container, for a hosting service or any Docker host
    "render.yaml",                                      # what Render makes from the Deploy to Render link
    "fly.toml",                                         # what Fly.io deploys, with the guided command's copy of it
    "deploy/requirements.txt",                          # the container's packages, each pinned with its hashes
    ".claude-plugin/plugin.json",                       # the Claude Code plugin: its manifest, hooks and skill
    ".claude-plugin/marketplace.json",                  # and Claude Code's list of it, this repository
    "hooks/hooks.json", "hooks/*.sh",
    "skills/*/SKILL.md", "skills/*/*.py",
    "plugin.json",                                      # the Codex plugin: its manifest, in OpenAI's portable form
    ".agents/plugins/marketplace.json",                 # and its marketplace, this repository

    "src/parsica_chronicle/*.py",
    "src/parsica_chronicle/engine/*.py",
    "src/parsica_chronicle/static/brand/*.svg",         # Chronicle's brand marks
    "src/parsica_chronicle/static/fonts/*-OFL.txt",     # each font's license, beside it
    "src/parsica_chronicle/static/fonts/*.woff2",       # the pages' fonts (BINARY below)
    "tests/*.py",
    # What the suite keeps of each release, made by that release's own code (tools/release_fixture.py): its store
    # as text, its settings file, and what the folder holds. No key is in them: a store keeps only hashes.
    "tests/releases/*/store.sql", "tests/releases/*/settings.json", "tests/releases/*/fixture.json",
    "tools/*.py",
)

# The files that are not text, and the bytes each has to start with. They are not read as text.
BINARY = {"src/parsica_chronicle/static/fonts/*.woff2": b"wOF2"}

# Where a credential-shaped line is expected: the file, and the labels the gate may give lines in it.
EXPECTED: dict[str, set[str]] = {
    "src/parsica_chronicle/gates.py": {"a private key"},                 # the patterns themselves
    "tests/test_gates.py": {"a private key"},                            # the marker alone, as a fixture
    "tests/test_oauth.py": {"a password assignment"},                    # password="..." keyword arguments
}

# The made-up ids the tests use.
FIXTURE_IDS = {"r_0123456789", "r_0000000000", "j_0000000000", "j_0000000001", "j_0000000002",
               "r_0a1b2c3d4e", "j_5f6a7b8c9d"}
STORE_ID = re.compile(r"\b[rj]_[0-9a-f]{10}\b")


def tracked() -> list[str]:
    """The files git tracks, or every file under the root when this is not a git checkout."""
    try:
        out = subprocess.run(["git", "-C", str(ROOT), "ls-files"], capture_output=True, text=True, check=True).stdout
        names = [line for line in out.split("\n") if line]
        if names:
            return names
    except (OSError, subprocess.CalledProcessError):
        pass
    skip = {".git", "__pycache__", ".venv", "venv", "build", "dist", ".pytest_cache"}
    return sorted(str(p.relative_to(ROOT)).replace("\\", "/") for p in ROOT.rglob("*")
                  if p.is_file() and not skip.intersection(p.relative_to(ROOT).parts)
                  and not any(part.endswith(".egg-info") for part in p.relative_to(ROOT).parts))


def matches(name: str, pattern: str) -> bool:
    expression = "".join("[^/]*" if ch == "*" else re.escape(ch) for ch in pattern)
    return re.fullmatch(expression, name) is not None


def allowed(name: str) -> bool:
    return any(matches(name, pattern) for pattern in ALLOWED)


def binary_start(name: str) -> bytes | None:
    """The bytes a file that is not text has to start with, or None for a text file."""
    for pattern, start in BINARY.items():
        if matches(name, pattern):
            return start
    return None


# Check 5: the files shipped under SHIPPED, and the table in RECORD that gives each one's SHA-256.
SHIPPED = "src/parsica_chronicle/static/"
RECORD = "PROVENANCE.md"
RECORDED_LINE = re.compile(r"^\| `([a-z]+/[^`/]+)` \| `([0-9a-f]{64})` \|")


def recorded() -> dict[str, str]:
    """The SHA-256 that RECORD gives each file under SHIPPED, by its path there. A RECORD that cannot be read gives
    none, and every shipped file then fails for want of a line."""
    try:
        text = (ROOT / RECORD).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return {}
    return {found.group(1): found.group(2) for found in map(RECORDED_LINE.match, text.split("\n")) if found}


def checksum_problems(names: list[str]) -> list[str]:
    """Each shipped file among *names* held to its line in RECORD: one that is empty, differs from its SHA-256 or
    has no line, and a line for a file the tree does not hold."""
    record, problems = recorded(), []
    shipped = [name for name in names if name.startswith(SHIPPED)]
    for name in shipped:
        try:
            data = (ROOT / name).read_bytes()
        except OSError as exc:
            problems.append(f"{name}: cannot be read ({type(exc).__name__})")
            continue
        want = record.get(name.removeprefix(SHIPPED))
        if not data:
            problems.append(f"{name}: empty")
        elif want is None:
            problems.append(f"{name}: no SHA-256 for it in {RECORD}")
        elif hashlib.sha256(data).hexdigest() != want:
            problems.append(f"{name}: not the file {RECORD} records (its SHA-256 differs)")
    for gone in sorted(set(record) - {name.removeprefix(SHIPPED) for name in shipped}):
        problems.append(f"{SHIPPED}{gone}: in {RECORD} and not in the tree")
    return problems


def main() -> int:
    problems: list[str] = []
    names = tracked()
    for name in names:
        if not allowed(name):
            problems.append(f"{name}: not an expected file (see ALLOWED in tools/check_tree.py)")
            continue
        start = binary_start(name)
        if start is not None:
            try:
                head = (ROOT / name).read_bytes()[:len(start)]
            except OSError as exc:
                problems.append(f"{name}: cannot be read ({type(exc).__name__})")
                continue
            if head != start:                   # an empty file too: it does not start as its kind does
                problems.append(f"{name}: not the kind of file its name says (see BINARY in tools/check_tree.py)")
            continue
        try:
            text = (ROOT / name).read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError) as exc:
            problems.append(f"{name}: cannot be read as text ({type(exc).__name__})")
            continue
        for number, line in enumerate(text.split("\n"), 1):
            for label, pattern in CREDENTIAL_PATTERNS:
                if pattern.search(line):
                    if label not in EXPECTED.get(name, set()):
                        problems.append(f"{name}:{number}: looks like {label}")
                    break
            for found in STORE_ID.findall(line):
                if found not in FIXTURE_IDS:
                    problems.append(f"{name}:{number}: a record or journal id that is not a listed fixture id")
    problems.extend(checksum_problems(names))
    for problem in problems:
        print(problem)
    print(f"check_tree: {len(names)} files, {len(problems)} problem(s)")
    return 1 if problems else 0


if __name__ == "__main__":
    raise SystemExit(main())
