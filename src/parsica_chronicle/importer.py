"""Seed the store from a claude.ai memory export.

The export is a JSON file per account: {"account_uuid": ..., "memory_files": [
{"path": "/areas/storefront.md", "content": "...", "updated_at": "..."}]}. Each
file is a markdown page with frontmatter (name, description, aliases) and one
memory per bullet line, most prefixed [stated], some dated, most ending in a
source id in brackets. One bullet becomes one record.

Mapping:
    text        the line without the [stated] prefix, the trailing [s:...] id and a leading ISO date
    source      from the prefix; stated when there is none
    kind        preference for /preferences.md; reference for a line that is mainly a path or URL;
                decision for a line that records a decision in its own words; fact otherwise
    pinned      never: a pin is made only on the user's own words (the pin rule), so an import writes ordinary records
    subject     the file's frontmatter name
    tags        the aliases, the top-level folder, and import
    created_at  the date at the start of the line, else the file's updated_at
    session     import-<date>, surface import, seat the account's short id

Safe to run twice: a line whose file and line number are already in the store
is skipped; a line whose text is already there bumps the sighting count, and the
sighting names the file and line it came from.
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable

from . import linkrules
from .gates import find_repeat, first_credential, flatten, mask_credentials, normalize
from .store import Store, iso, parse_iso, utcnow

log = logging.getLogger("parsica_chronicle.import")

_SOURCE_PREFIX = re.compile(r"^\[(stated|verified|inferred)\]\s*", re.IGNORECASE)
_SOURCE_ID = re.compile(r"\s*\[s:[^\]]*\]\s*$")
_LEADING_DATE = re.compile(r"^(\d{4}-\d{2}-\d{2})\s*:\s*")
_URL = re.compile(r"https?://\S+", re.IGNORECASE)
_PATHLIKE = re.compile(r"(?:^|\s)(?:~|\.{1,2})?/[\w.@-]+(?:/[\w.@-]+)+")
_DECISION = re.compile(
    r"\b(decided|decision|chose|chosen|going with|went with|agreed|settled on|ruled out|will use|switched to|picked)\b",
    re.IGNORECASE,
)
_LIST = re.compile(r"^\[(.*)\]$")


@dataclass
class ImportReport:
    files: int = 0
    lines: int = 0
    written: int = 0
    exact_duplicates: int = 0
    fuzzy_duplicates: int = 0
    already_imported: int = 0
    refused_credentials: int = 0
    skipped_short: int = 0
    by_kind: dict[str, int] = field(default_factory=dict)

    def summary(self) -> str:
        kinds = ", ".join(f"{k} {n}" for k, n in sorted(self.by_kind.items()))
        return (
            f"{self.files} files, {self.lines} bullet lines: {self.written} records written ({kinds}); "
            f"{self.exact_duplicates} exact duplicates and {self.fuzzy_duplicates} near duplicates counted as sightings; "
            f"{self.already_imported} lines already imported; {self.refused_credentials} refused by the credential gate; "
            f"{self.skipped_short} too short to keep"
        )


@dataclass
class Bullet:
    line_no: int
    text: str


def parse_frontmatter(content: str) -> tuple[dict[str, Any], int]:
    """Return (frontmatter, number of lines it occupied)."""
    lines = content.splitlines()
    if not lines or lines[0].strip() != "---":
        return {}, 0
    meta: dict[str, Any] = {}
    for i in range(1, len(lines)):
        if lines[i].strip() == "---":
            return meta, i + 1
        key, sep, value = lines[i].partition(":")
        if not sep:
            continue
        key = key.strip().lower()
        value = value.strip()
        m = _LIST.match(value)
        if m:
            meta[key] = [v.strip().strip("'\"") for v in m.group(1).split(",") if v.strip()]
        else:
            meta[key] = value.strip("'\"")
    return meta, 0


def parse_bullets(content: str, start: int) -> list[Bullet]:
    """Bullets after the frontmatter, continuation lines joined to their bullet."""
    bullets: list[Bullet] = []
    lines = content.splitlines()
    for idx in range(start, len(lines)):
        raw = lines[idx]
        stripped = raw.strip()
        if not stripped:
            continue
        if stripped.startswith("#"):
            continue
        if stripped.startswith("- ") or stripped == "-":
            bullets.append(Bullet(idx + 1, stripped[2:].strip()))
        elif bullets and (raw.startswith((" ", "\t")) or not stripped.startswith("-")):
            bullets[-1].text = (bullets[-1].text + " " + stripped).strip()
    return bullets


def classify(text: str, path: str) -> str:
    if path.endswith("/preferences.md"):
        return "preference"
    if _URL.search(text) or (_PATHLIKE.search(text) and len(text) < 240):
        return "reference"
    if _DECISION.search(text):
        return "decision"
    return "fact"


def split_line(text: str) -> tuple[str, str, str | None]:
    """Return (clean text, source, created date or None) for one bullet."""
    source = "stated"
    m = _SOURCE_PREFIX.match(text)
    if m:
        source = m.group(1).lower()
        text = text[m.end():]
    text = _SOURCE_ID.sub("", text)
    while _SOURCE_ID.search(text):
        text = _SOURCE_ID.sub("", text)
    created = None
    m = _LEADING_DATE.match(text)
    if m:
        parsed = parse_iso(m.group(1) + "T00:00:00Z")
        if parsed is not None:
            created = iso(parsed)
            text = text[m.end():]
    return flatten(text), source, created


def _tags_for(path: str, meta: dict[str, Any]) -> list[str]:
    tags: list[str] = []
    for alias in meta.get("aliases") or []:
        alias = str(alias).strip().lower()
        if alias and alias not in tags:
            tags.append(alias[:80])
    parts = [p for p in path.split("/") if p]
    if len(parts) > 1 and parts[0] not in tags:
        tags.append(parts[0])
    tags.append("import")
    return tags[:12]


def import_export(store: Store, export: dict[str, Any], *, report: ImportReport | None = None,
                  session: str | None = None) -> ImportReport:
    report = report or ImportReport()
    account = str(export.get("account_uuid") or "unknown")
    seat = account[:8]
    session = session or f"import-{utcnow().strftime('%Y-%m-%d')}"
    for mem in export.get("memory_files") or []:
        path = str(mem.get("path") or "")
        content = str(mem.get("content") or "")
        updated = parse_iso(str(mem.get("updated_at") or "")) or utcnow()
        meta, body_start = parse_frontmatter(content)
        subject = str(meta.get("name") or Path(path).stem or "").strip().lower() or None
        tags = _tags_for(path, meta)
        origin_file = f"{seat}:{path}"
        # Every field a record stores passes the gate: the path (kept as the record's origin), the subject
        # and the tags, raw and as stored. A file that fails refuses all its lines.
        file_refusal = first_credential((
            ("path", path), ("subject", [meta.get("name"), subject]),
            ("tags", [meta.get("aliases"), tags]),
        ), store.secrets)
        shown_origin = mask_credentials(origin_file, store.secrets)[0]     # never log a credential
        report.files += 1
        for bullet in parse_bullets(content, body_start):
            report.lines += 1
            text, source, created = split_line(bullet.text)
            if len(text) < 3:
                report.skipped_short += 1
                continue
            if store.origin_seen(origin_file, bullet.line_no):
                report.already_imported += 1
                continue
            refusal = file_refusal or first_credential((("text", text),), store.secrets)
            if refusal:
                report.refused_credentials += 1
                log.warning("credential gate refused %s line %d: the %s field", shown_origin, bullet.line_no, refusal[0])
                continue
            kind = classify(text, path)
            # Each text once per project. The look and the write are one transaction (store.writing), with the
            # line's mark in it: a seat writing the same text while the import runs comes before this line or
            # after it, and the import goes on either way.
            with store.writing() as now:
                duplicate, elsewhere = find_repeat(now, text, subject)
                if duplicate is not None:
                    now.bump_sighting(duplicate.record_id, how=duplicate.how, similarity=duplicate.similarity,
                                      session=session, surface="import", seat=seat, source=source,
                                      refs=[f"{origin_file}:{bullet.line_no}"], text=text)
                    now.mark_origin_seen(origin_file, bullet.line_no, duplicate.record_id)
                else:
                    record_id = now.insert_record(
                        kind=kind, text=text, text_norm=normalize(text), source=source, subject=subject, tags=tags,
                        pinned=False, session=session, surface="import", seat=seat,
                        created_at=created or iso(updated), origin_file=origin_file, origin_line=bullet.line_no,
                        links=[linkrules.elsewhere(now, elsewhere)] if elsewhere is not None else (),
                    )
                    now.mark_origin_seen(origin_file, bullet.line_no, record_id)
            if duplicate is not None:
                if duplicate.how == "exact":
                    report.exact_duplicates += 1
                else:
                    report.fuzzy_duplicates += 1
                continue
            report.written += 1
            report.by_kind[kind] = report.by_kind.get(kind, 0) + 1
    return report


def import_files(store: Store, paths: Iterable[str | Path]) -> ImportReport:
    report = ImportReport()
    session = f"import-{utcnow().strftime('%Y-%m-%d')}"
    for path in paths:
        with open(path, encoding="utf-8") as handle:
            export = json.load(handle)
        import_export(store, export, report=report, session=session)
    return report
