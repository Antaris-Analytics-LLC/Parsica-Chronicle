"""Plain-text rendering of records, journal entries, budgets and the trailer line.

Every tool reply is text a model reads. Each record carries its header inline
(id, kind, source, subject, date) so content never travels without its
provenance. Nothing here is cut mid-entry without saying so: a budget drops
whole entries and says how many it dropped, and the few a section always shows
(its floor) come in brief, each with where to read the rest.
"""

from __future__ import annotations

import html
import re
from datetime import datetime, timezone, tzinfo
from typing import Any, Callable, Iterable, Mapping, Sequence
from urllib.parse import urlencode
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from . import board, colors, look
from .store import EXACT_MARK, POSTED_TAG, SEATS, for_label, iso, parse_iso, seat_word, short_session, utcnow

SUPERSEDED_LINE = "SUPERSEDED by {by}: kept for history, do not rely on it"

# What a session reads in its opening, memory_open and journal_read: a Codex session reads what a Claude Code session
# reads. Codex sessions used to keep to their own project; the code that did stays, and focus mode (store layout 24)
# turns it on for a session that asks.

# What a session in focus mode reads at the top of its opening and of memory_open.
FOCUS_LINE = ("Focus mode is on for this session: what it reads keeps to {subject}, with every pin and any note "
              "addressed to it by its id. journal_read with subject, or memory_search, reaches the other projects; "
              "memory_open with focus=false turns it off.")


def narrowed(session: Mapping[str, Any] | None) -> bool:
    """Whether a session's opening, memory_open and journal_read keep to its own project: focus mode, which a
    session turns on and off for itself with memory_open's focus: per session, never across all
    of them, and with no quote needed. Off until it does, so a Codex session reads what a Claude Code session reads.

    Switched on, a read keeps to the project it is about: that project's board items, handoffs, notes, checkpoints
    and records; every pin; and any note addressed to this session by its id, whatever its project. A board item
    with no project stays out. A session with no project keeps to none at all, every pin and nothing else, as main
    kept a Codex session; focus mode needs a project to turn on."""
    return bool(session and session.get("focus_on"))


def age(stamp: str | None, now: datetime | None = None) -> str:
    then = parse_iso(stamp)
    if then is None:
        return "unknown age"
    now = now or utcnow()
    seconds = max(0, int((now - then).total_seconds()))
    if seconds < 60:
        return "just now"
    minutes = seconds // 60
    if minutes < 60:
        return f"{minutes} min ago"
    hours = minutes // 60
    if hours < 48:
        return f"{hours} h ago"
    days = hours // 24
    if days < 60:
        return f"{days} d ago"
    months = days // 30
    return f"{months} mo ago"


def date_of(stamp: str | None) -> str:
    return (stamp or "")[:10] or "undated"


def time_of(stamp: str | None) -> str:
    if not stamp:
        return "undated"
    return stamp[:16].replace("T", " ") + "Z" if len(stamp) >= 16 else stamp


def indent(text: str, prefix: str = "  ") -> str:
    return "\n".join(prefix + line if line.strip() else line for line in text.splitlines()) or prefix


PAGE_SNAPSHOT_PREVIEW = 800
BRIEF_RECORD_CHARS = 300
NEIGHBOR_CHARS = 380       # a neighbor line under a search hit
TURN_PASSAGE = 600         # the part of a turn's prompt or reply a search hit shows
SECTION_FLOOR = 3          # entries a reading section always shows, in brief once its budget is spent

# Bookkeeping tags the import adds to every line; stored and filterable, not worth a header slot.
HIDDEN_TAGS = frozenset({"import", "areas", "topics", "people"})


def shortened(text: str, limit: int, entry_id: Any, what: str) -> str:
    """*text* whole when it fits in *limit*; else cut at a word, with how much was left out and the
    memory_search call that returns the whole entry by its id. Every shortened entry points there:
    an id lookup is the one read that never shortens."""
    if len(text) <= limit:
        return text
    cut = text[:limit].rsplit(" ", 1)[0].rstrip()
    return cut + f" ... ({len(text) - len(cut):,} more characters; memory_search {entry_id} for the whole {what})"


def best_passage(text: str, span: tuple[int, int] | None, passage: tuple[int, int] | None, entry_id: Any,
                 what: str) -> str | None:
    """A long entry's best passage, for a search hit the ranker scored by it (its passages switch): the passage's own
    words, with which passage it is, how much was left out, and the memory_search call that returns the whole entry.
    None when there is no span, or one that does not fit the text."""
    if span is None:
        return None
    start, end = span
    if not 0 <= start < end <= len(text):
        return None
    shown = text[start:end].strip()
    n, of = passage or (0, 0)
    return (("... " if start > 0 else "") + shown + (" ..." if end < len(text) else "")
            + f" (passage {n} of {of}, {len(text) - len(shown):,} more characters; memory_search {entry_id} for the "
              f"whole {what})")


# Where a refused pin try names no entry, what stands in its place. memory_pin keeps what it was given for the id only
# when that has the shape of one (store.log_pin_refusal), so its try without one was for an id of the wrong shape, and
# says so. Before, it read "a new record", which memory_pin never pins.
WRONG_ID = "an id of the wrong shape (not kept)"


def refused_entry(row: Mapping[str, Any]) -> str:
    """What a refused pin try with no entry kept was for, in words. The pin log says it the same way to a session
    (memory_pin with history) and on the Pins page: memory_pin's is WRONG_ID; any other tool's is the record it was
    writing."""
    return WRONG_ID if row.get("tool") == "memory_pin" else "a new record"


def model_phrase(row: Mapping[str, Any]) -> str | None:
    """The model that wrote an entry and how that is known, in a few words; None when none is recorded. A session's
    word about itself is marked as its own, since a session can be wrong about which model it is."""
    model = row.get("model")
    if not model:
        return None
    how = row.get("model_from")
    if how == "background":
        version = row.get("prompt_version")
        return f"{model} for the background work" + (f", prompt {version}" if version else "")
    if how in ("write", "open"):
        return f"{model} by its own word"
    return f"{model} per its client"


def record_block(rec: Mapping[str, Any], *, show_tags: bool = True, now: datetime | None = None,
                 full: bool = False, brief: bool = False, cut_at: int | None = None,
                 span: tuple[int, int] | None = None, passage: tuple[int, int] | None = None) -> str:
    """One record: its header, then the text, gist, refs and version lines. With brief=True, the header
    and the text alone, cut at BRIEF_RECORD_CHARS (or at cut_at) with where to read the rest. With a span (a
    search hit the ranker scored by its best passage), that passage in place of the whole text."""
    if rec.get("system") == "page":
        text = str(rec.get("text", ""))
        header = (f"{rec.get('id', '?')}  page snapshot · session {rec.get('session') or '?'} · "
                  f"{date_of(rec.get('created_at'))} · {len(text):,} characters")
        if not full:
            text = (best_passage(text, span, passage, rec.get("id"), "page")
                    or shortened(text, PAGE_SNAPSHOT_PREVIEW, rec.get("id"), "page"))
        return header + "\n" + indent(text)
    parts = [rec.get("kind", "?"), rec.get("source", "?")]
    if rec.get("subject"):
        parts.append(str(rec["subject"]))
    parts.append(date_of(rec.get("created_at")))
    if rec.get("pinned"):
        parts.append("pinned")
    if (rec.get("sighting_count") or 1) > 1:
        parts.append(f"seen {rec['sighting_count']}x")
    tags = [t for t in (rec.get("tags") or []) if t and t not in HIDDEN_TAGS]
    if show_tags and tags:
        parts.append("tags: " + ", ".join(tags[:6]) + (" ..." if len(tags) > 6 else ""))
    header = f"{rec.get('id', '?')}  " + " · ".join(parts)
    if brief or cut_at:
        return header + "\n" + indent(shortened(str(rec.get("text", "")), cut_at or BRIEF_RECORD_CHARS, rec.get("id"),
                                                "record"))
    text = str(rec.get("text", ""))
    lines = [header, indent(best_passage(text, span, passage, rec.get("id"), "record") or text)]
    written_as = model_phrase(rec)
    if written_as:
        lines.append(indent("model: " + written_as))
    if rec.get("gist"):
        lines.append(indent("gist: " + str(rec["gist"])))
    if rec.get("refs"):
        lines.append(indent("refs: " + "; ".join(str(r) for r in rec["refs"])))
    if rec.get("supersedes"):
        lines.append(indent(f"supersedes {rec['supersedes']}"))
    if rec.get("superseded_by"):
        lines.append(indent(SUPERSEDED_LINE.format(by=rec["superseded_by"])))
    return "\n".join(lines)


BRIEF_CHARS = 400


def journal_block(entry: Mapping[str, Any], *, now: datetime | None = None, brief: bool = False,
                  cut_at: int | None = None, show_tags: bool = True, span: tuple[int, int] | None = None,
                  passage: tuple[int, int] | None = None) -> str:
    """One journal entry: a header with kind, subject, session, time and addressee, then the text.
    With brief=True the text is cut at BRIEF_CHARS, and with cut_at at that many characters, each with
    the memory_search call that returns it whole. With a span (a search hit the ranker scored by its best
    passage), that passage in place of the whole text."""
    session = short_session(entry.get("session")) if entry.get("session") else "no session"
    surface = entry.get("surface") or "unknown"
    kind = str(entry.get("kind", "?"))
    parts = [kind]
    if entry.get("subject"):
        parts.append(f"subject {entry['subject']}")
    written_as = model_phrase(entry)
    parts.append(f"session {session} ({surface}" + (f", {written_as})" if written_as else ")"))
    parts.append(f"{time_of(entry.get('created_at'))} ({age(entry.get('created_at'), now)})")
    if kind in ("handoff", "note") or entry.get("for_"):
        parts.append(f"for {for_label(entry.get('for_'))}")
    if kind == "note" and entry.get("note_status"):
        parts.append(f"status {entry['note_status']}")
    if entry.get("turns_from") is not None and entry.get("turns_to") is not None:
        parts.append(f"turns {entry['turns_from']} to {entry['turns_to']}")
    tags = [t for t in (entry.get("tags") or []) if t and t != entry.get("subject")]
    if show_tags and tags:
        parts.append("tags: " + ", ".join(tags[:6]))
    header = f"{entry.get('id', '?')}  " + " · ".join(parts)
    text = str(entry.get("text", ""))
    if brief or cut_at:
        text = shortened(text, cut_at or BRIEF_CHARS, entry.get("id"), "entry")
    else:
        text = best_passage(text, span, passage, entry.get("id"), "entry") or text
    return header + "\n" + indent(text)


def shown_whole(entries: Sequence[Mapping[str, Any]], budget: "Budget", *, cut_at: int | None = None) -> list[str]:
    """The ids of the entries that the budget's last section put whole into the response: the ones given whole, and
    the ones given in brief, or cut at *cut_at*, whose text was short enough not to be cut. A note is seen only when
    it was put whole into a response (store.stamp_seen); one shown in part is not."""
    whole = []
    for place, in_full in budget.shown:
        limit = cut_at if cut_at else (None if in_full else BRIEF_CHARS)
        if limit is None or len(str(entries[place].get("text", ""))) <= limit:
            whole.append(entries[place]["id"])
    return whole


JOURNAL_PAGE_LIMIT = 50     # entries a page of GET /journal.md shows when the address asks for no other number
JOURNAL_PAGE_MAX = 500
_ENTRY_ID = re.compile(r"j_[0-9a-f]{10}")


class PageError(ValueError):
    """A journal page address that can't be read; the message says why."""


def page_cursor(store, before: str | None) -> tuple[str, int] | None:
    """?before= on the journal page, as a place in newest-first order (store.journal_entries): right after an
    entry, given by its id, or before a date or a time. None when the address has none."""
    value = (before or "").strip()
    if not value:
        return None
    if _ENTRY_ID.fullmatch(value.lower()):
        entry = store.get_journal(value.lower())
        if entry is None:
            raise PageError(f"there is no journal entry {value}")
        return entry["created_at"], int(entry["jid"])
    moment = parse_iso(value)
    if moment is None:
        raise PageError("before must be a journal entry id (j_...) or a date or a time, such as 2026-01-20"
                        " or 2026-01-20T14:30Z")
    return iso(moment), 0


def _page_address(base: str, subject: str | None, limit: int, before: str | None = None,
                  surface: str | None = None, tag: str | None = None) -> str:
    query = {**({"subject": subject} if subject else {}), **({"surface": surface} if surface else {}),
             **({"tag": tag} if tag else {}),
             **({"limit": limit} if limit != JOURNAL_PAGE_LIMIT else {}), **({"before": before} if before else {})}
    return f"{base}/journal.md" + (f"?{urlencode(query)}" if query else "")


def journal_page(store, subject: str | None = None, limit: int = JOURNAL_PAGE_LIMIT, before: str | None = None,
                 now: datetime | None = None, base: str = "", surface: str | None = None,
                 tag: str | None = None) -> str:
    """GET /journal.md: the journal to read in a browser, newest first, *limit* entries a page, one subject's
    when *subject* is given and one seat's when *surface* is, each whole with the header journal_read gives it;
    the subjects and the seats in use with their counts, so the reader knows what to ask for; the address of the
    next, older page; and every page, with the times it spans and its address. *before* starts the page right
    after an entry or before a date or a time (page_cursor; PageError when it is neither). Every address starts
    with *base*, the service's public address, so it can be copied whole. With *tag*, only the entries that carry
    it, or for "posted" the entries filed under an item still on the board. It only reads: no entry is marked read
    and no session is touched."""
    now = now or utcnow()
    surface = seat_word(surface) if surface else None
    view = _journal_view(store, subject, limit, before, surface, tag)
    entries, subjects, seats = view["entries"], view["subjects"], view["seats"]
    lines = [_page_summary(view, subject, before, now, surface=surface, tag=tag)]
    if view["cursor"]:
        lines.append(f"Back to the newest: {_page_address(base, subject, limit, surface=surface, tag=tag)}")
    if tag:
        lines.append(f"Every entry: {_page_address(base, subject, limit, surface=surface)}")
    if subjects:
        hint = (f"All of them: {_page_address(base, None, limit, surface=surface, tag=tag)}" if subject
                else f"One alone: {_page_address(base, subjects[0][0], limit, surface=surface, tag=tag)}")
        lines.append("Subjects: " + ", ".join(f"{name} ({n:,})" for name, n in subjects) + f". {hint}")
    if seats:
        hint = (f"Every seat: {_page_address(base, subject, limit, tag=tag)}" if surface
                else f"One alone: {_page_address(base, subject, limit, surface=seats[0][0], tag=tag)}")
        lines.append("Seats: " + ", ".join(f"{seat_label(seat)} ({n:,})" for seat, n, _words in seats) + f". {hint}")
    parts = ["# " + _page_title(subject, surface, tag), "\n".join(lines)]
    pinned = store.board_items(subject=subject) if not view["cursor"] else []
    if pinned:                                        # the bulletin board, on the newest page (board.py)
        parts.append("\n".join([board.title(pinned)] + ["  " + board.line(item) for item in pinned]
                               + [board.BOARD_HINT]))
    parts += [journal_block(entry, now=now) for entry in entries]
    left = view["older"] - len(entries)
    if left > 0:
        parts.append(f"{left:,} older {'entry is' if left == 1 else 'entries are'} not shown. Next page:\n"
                     f"{_page_address(base, subject, limit, entries[-1]['id'], surface, tag)}")
    if view["pages"] > 1:
        width = len(f"{view['pages']:,}")
        rows = [f"  {k:>{width},}  {top} to {bottom}  {address}" + ("  (this page)" if here else "")
                for k, top, bottom, address, here in _page_rows(view, base, subject, limit, surface=surface,
                                                                 tag=tag)]
        parts.append(f"Pages of {limit:,}, newest first:\n" + "\n".join(rows))
    return "\n\n".join(parts) + "\n"


def _page_title(subject: str | None, surface: str | None, tag: str | None = None) -> str:
    """Chronicle journal, then the subject, the seat and the tag the page keeps to, when it keeps to any."""
    scope = ", ".join(part for part in (subject, seat_label(surface) if surface else None, _tag_phrase(tag)) if part)
    return "Chronicle journal" + (f": {scope}" if scope else "")


def _journal_view(store, subject: str | None, limit: int, before: str | None,
                  surface: str | None = None, tag: str | None = None) -> dict[str, Any]:
    """What both forms of the journal page show, read once: the page's entries, where they sit in the journal,
    the subjects and the surfaces in use and the page grid. *surface* is a surface's word (seat_word); every word
    stored for it counts."""
    # One snapshot for every read below: the order, the count and the entries are of the same moment, so an
    # entry that leaves the filter while the page is built (a board item closed, with tag=posted) cannot be in
    # one of them and missing from another.
    with store.reading():
        cursor = page_cursor(store, before)
        subjects = store.journal_subjects()
        seats = _seats(store.journal_surfaces())
        words = next((stored for seat, _n, stored in seats if seat == surface), (surface,)) if surface else None
        order = store.journal_order(subject, words, tag)  # (id, time) of every entry, newest first: the page grid
        total = len(order)
        older = store.journal_count(subject=subject, surface=words, before=cursor, tag=tag) if cursor else total
        entries = (store.journal_entries(subject=subject, surface=words, before=cursor, limit=limit, tag=tag)
                   if older else [])
    if not entries:
        older = 0         # a page with nothing on it has nothing after it either: no next page is looked for
    older = max(older, len(entries))
    total = max(total, older)
    first = total - older + 1
    page = (first - 1) // limit + 1 if entries and (first - 1) % limit == 0 else None    # None: off the grid
    return {"cursor": cursor, "subjects": subjects, "seats": seats, "order": order, "total": total, "older": older,
            "entries": entries, "first": first, "page": page, "pages": -(-len(order) // limit)}


def _tag_phrase(tag: str | None) -> str | None:
    """How a page names the tag it keeps to."""
    if not tag:
        return None
    if tag.startswith(EXACT_MARK):
        return f"tagged {tag[len(EXACT_MARK):]} (the tag itself)"
    return "filed under items on the board" if tag == POSTED_TAG else f"tagged {tag}"


def _page_summary(view: Mapping[str, Any], subject: str | None, before: str | None, now: datetime,
                  show: Callable[[str | None], str] = time_of, surface: str | None = None,
                  tag: str | None = None) -> str:
    on = ((f" on {subject}" if subject else "") + (f" from {seat_label(surface)}" if surface else "")
          + (f", {_tag_phrase(tag)}" if tag else ""))
    stamp = show(iso(now))
    entries, first, total, page, pages = view["entries"], view["first"], view["total"], view["page"], view["pages"]
    if entries:
        last = first + len(entries) - 1
        span = f"entry {first:,}" if first == last else f"entries {first:,} to {last:,}"
        where = f", page {page:,} of {pages:,}" if page and pages > 1 else ""
        return f"Newest first: {span} of {total:,}{on}{where}, as of {stamp}."
    if view["cursor"]:
        return f"No journal entries{on} before {(before or '').strip()}, as of {stamp}."
    return f"No journal entries{on}, as of {stamp}."


def _page_rows(view: Mapping[str, Any], base: str, subject: str | None, limit: int,
               show: Callable[[str | None], str] = time_of,
               surface: str | None = None, tag: str | None = None) -> list[tuple[int, str, str, str, bool]]:
    """Every page of the grid: its number, the times of its newest and oldest entries, its address, and
    whether it is the page being read."""
    order, rows = view["order"], []
    for k in range(view["pages"]):
        top, bottom = order[k * limit], order[min((k + 1) * limit, len(order)) - 1]
        address = _page_address(base, subject, limit, order[k * limit - 1][0] if k else None, surface, tag)
        rows.append((k + 1, show(top[1]), show(bottom[1]), address, view["page"] == k + 1))
    return rows


# The journal page for a browser: the same page, easier on the eyes, in the look every page shares (look.py), dark
# only, in the Parsica style. The style sheet sits inline and its hash stands in the policy; the fonts and the
# brand art come from this service's /static/; the page runs no script, and every piece of text on it is escaped,
# so an entry can only ever show as words.
JOURNAL_CSS = look.STYLE
JOURNAL_CSP = look.policy("'none'")
_PAGE_KINDS = ("handoff", "checkpoint", "note")
# The surface an entry was written from, as the page names it: the five in a fixed order, the
# three OpenAI ones in the ChatGPT green and the two Claude ones in Anthropic's clay, each its own fill. Any other word
# shows as itself, in grey; so does unknown, for an entry whose session never said.
SURFACE_WORD = re.compile(r"[a-z0-9-]{1,20}")      # what ?surface= may be: a surface's word, as every link here has it


def seat_label(surface: str | None) -> str:
    """What the page calls *surface*: its name for one of the five, else its word."""
    word = seat_word(surface)
    return SEATS.get(word, word)


# The quiet line under the journal page's subjects: a subject is colored only by a session, on the user's words.
COLOR_HINT = "To color a subject, ask your session."


def _seat_class(surface: str | None) -> str:
    word = seat_word(surface)
    return f"seat-{word}" if word in SEATS else "seat-other"


def _seats(surfaces: Iterable[tuple[str, int]]) -> list[tuple[str, int, tuple[str, ...]]]:
    """The surfaces in use as the page lists them: each word with its count and the stored words behind it (an
    older spelling counts with its surface), the five in their fixed order, then any other word by count, unknown last."""
    counts: dict[str, int] = {}
    stored: dict[str, list[str]] = {}
    for word, n in surfaces:
        seat = seat_word(word)
        counts[seat] = counts.get(seat, 0) + n
        stored.setdefault(seat, []).append(word)
    rank = {word: i for i, word in enumerate(SEATS)}
    order = sorted(counts, key=lambda seat: (rank.get(seat, len(rank)), seat == "unknown", -counts[seat], seat))
    return [(seat, counts[seat], tuple(stored[seat])) for seat in order]


# The time zone of the page a person reads in a browser when the caller names none. The service passes its
# CHRONICLE_TIMEZONE setting. The store keeps UTC, and so do the plain-text page and everything a session reads.
PAGE_ZONE = "UTC"


BOARD_SAY = "Add a task to the board: check last week's backups."     # what the empty board shows a person saying


def _board_panel(items: Sequence[Mapping[str, Any]], base: str, subject: str | None) -> str:
    """The board at the top of the journal's newest page, whether anything is posted or not: each item's type, name
    (a link to the journal entries filed under it), status and id; or, with nothing posted, how to post one."""
    esc = html.escape
    out = ['<section class="panel" aria-label="The board">',
           f'<div class="panel-top"><span class="caps gold">The board, {len(items):,} open</span>'
           f'<a href="{esc(base)}/">Open the board</a></div>']
    for item in items:
        filed = _page_address(base, None, JOURNAL_PAGE_LIMIT, tag=f"item:{item['id']}")
        out.append(f'<div class="brow"><span class="caps gold">{esc(item["type"])}</span>'
                   f'<a class="btitle" href="{esc(filed)}">{esc(item["name"])}</a>'
                   f'<span class="caps dim">{esc(item["status"])}</span><span class="say dim">{esc(item["id"])}</span>'
                   "</div>")
    if not items:
        where = f" for {subject}" if subject else ""
        out.append(f'<div class="pempty"><img src="{look.MARK_SMALL}" alt="" width="40" height="47"><p>Nothing is '
                   f"posted{esc(where)}. To put something here, tell any session, in your own words, for example: "
                   f'<span class="say">{esc(BOARD_SAY)}</span></p></div>')
    out.append("</section>")
    return "\n".join(out)


def journal_page_html(store, subject: str | None = None, limit: int = JOURNAL_PAGE_LIMIT, before: str | None = None,
                      now: datetime | None = None, base: str = "", zone: str = PAGE_ZONE,
                      surface: str | None = None, tag: str | None = None) -> str:
    """GET /journal.md for a browser: what journal_page shows, as a page in the look every page shares (look.py):
    the way around at the top; on the newest page the board, posted items or not; then each entry under a heading
    for its day, its time first, its kind, its seat and its subject as labels, and its id, session and addressee
    below. The subjects, the seats, the next page and every page are links. Every time on it is in *zone*, and each
    day is that zone's day. Only reads, like journal_page."""
    now = now or utcnow()
    tz = _page_zone(zone)
    surface = seat_word(surface) if surface else None
    view = _journal_view(store, subject, limit, before, surface, tag)
    esc = html.escape
    paint = store.subject_colors()

    def show(stamp: str | None) -> str:
        when = parse_iso(stamp)
        return _local_stamp(when, tz, now) if when else "undated"

    title = _page_title(subject, surface, tag)
    chips = [f'<a class="chip{"" if subject else " here"}" '
             f'href="{esc(_page_address(base, None, limit, surface=surface, tag=tag))}">'
             "all subjects</a>"]
    for name, n in view["subjects"]:
        chips.append(f'<a class="chip {colors.css_class(paint.get(name))}{" here" if name == subject else ""}" '
                     f'href="{esc(_page_address(base, name, limit, surface=surface, tag=tag))}">{esc(name)}'
                     f'<span class="n">{n:,}</span></a>')
    seat_chips = [f'<a class="chip{"" if surface else " here"}" '
                  f'href="{esc(_page_address(base, subject, limit, tag=tag))}">'
                  "every seat</a>"]
    for seat, n, _words in view["seats"]:
        seat_chips.append(f'<a class="chip {_seat_class(seat)}{" here" if seat == surface else ""}" '
                          f'href="{esc(_page_address(base, subject, limit, surface=seat, tag=tag))}">'
                          f'{esc(seat_label(seat))}'
                          f'<span class="n">{n:,}</span></a>')
    out = [*look.head(title), "<body>", '<div class="wrap">', look.header(base, "journal"), "<header>",
           '<p class="eyebrow">Journal</p>', "<h1>What Each Session Left for the Next</h1>",
           f'<p class="summary">{esc(_page_summary(view, subject, before, now, show, surface, tag))}</p>',
           '<nav class="chips">' + "".join(chips) + "</nav>", f'<p class="hint">{esc(COLOR_HINT)}</p>',
           '<nav class="chips seats">' + "".join(seat_chips) + "</nav>"]
    if view["cursor"]:
        out.append(f'<p class="back"><a href="{esc(_page_address(base, subject, limit, surface=surface, tag=tag))}">'
                   "Back to the newest</a></p>")
    if tag:
        out.append(f'<p class="back"><a href="{esc(_page_address(base, subject, limit, surface=surface))}">'
                   "Every entry</a></p>")
    out += ["</header>", "<main>"]
    if not view["cursor"]:                            # the bulletin board, on the newest page, posted items or not
        out.append(_board_panel(store.board_items(subject=subject), base, subject))
    day: Any = object()                               # no entry's day: the first entry always opens one
    for entry in view["entries"]:
        when = parse_iso(entry.get("created_at"))
        when = when.astimezone(tz) if when else None
        if (when.date() if when else None) != day:
            day = when.date() if when else None
            out.append(f"<h2>{esc(_day_label(when, now.astimezone(tz)))}</h2>")
        out.append(_entry_card(entry, now, base, limit, paint, tz, tag))
    out.append("</main>")
    left = view["older"] - len(view["entries"])
    if left > 0:
        address = _page_address(base, subject, limit, view["entries"][-1]["id"], surface, tag)
        out.append(f'<p class="more">{left:,} older {"entry is" if left == 1 else "entries are"} not shown. '
                   f'<a href="{esc(address)}">Next page</a></p>')
    if view["pages"] > 1:
        out.append(f"<h2>Pages of {limit:,}, newest first</h2>")
        items = []
        for k, top, bottom, address, here in _page_rows(view, base, subject, limit, show, surface, tag):
            mark = ' class="here"' if here else ""
            items.append(f'<li{mark}><a href="{esc(address)}">Page {k:,}</a> {esc(top)} to {esc(bottom)}'
                         + (" (this page)" if here else "") + "</li>")
        out.append('<ol class="pages">' + "".join(items) + "</ol>")
    out += [look.footer(), "</div>", "</body>", "</html>"]
    return "\n".join(out) + "\n"


def _day_label(when: datetime | None, now: datetime) -> str:
    """*when*'s day as a heading; *when* and *now* are in the page's zone already."""
    if when is None:
        return "Undated"
    label = f"{when:%A}, {when:%B} {when.day}" + (f", {when.year}" if when.year != now.year else "")
    return label + (" (today)" if when.date() == now.date() else "")


def _page_zone(name: str) -> tzinfo:
    """The zone *name* from the system's time zone database; UTC where the database lacks it, so the page
    always renders, its times then labeled UTC."""
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError):
        return timezone.utc


def _clock(when: datetime) -> str:
    """A time of day as a reader in its zone says it: 8:53 PM PDT."""
    return when.strftime("%I:%M %p %Z").lstrip("0")


def _local_stamp(when: datetime, tz: tzinfo, now: datetime) -> str:
    """A moment in *tz* with its date: Mar 3, 8:53 PM PST, with the year when it is not this year."""
    when = when.astimezone(tz)
    year = f", {when.year}" if when.year != now.astimezone(tz).year else ""
    return f"{when:%b} {when.day}{year}, {_clock(when)}"


def _entry_card(entry: Mapping[str, Any], now: datetime, base: str, limit: int, paint: Mapping[str, str],
                tz: tzinfo = timezone.utc, tag: str | None = None) -> str:
    esc = html.escape
    kind = str(entry.get("kind") or "entry")
    subject = entry.get("subject")
    seat = seat_word(entry.get("surface"))
    when = parse_iso(entry.get("created_at"))
    top = [f'<time datetime="{esc(iso(when))}">{esc(_clock(when.astimezone(tz)))}</time>' if when
           else "<time>undated</time>",
           f'<span class="age">{esc(age(entry.get("created_at"), now))}</span>', f'<span class="kind">{esc(kind)}</span>',
           f'<a class="seat {_seat_class(seat)}" '
           f'href="{esc(_page_address(base, None, limit, surface=seat, tag=tag))}">'
           f'{esc(seat_label(seat))}</a>']
    if subject:
        top.append(f'<a class="subject {colors.css_class(paint.get(subject))}" '
                   f'href="{esc(_page_address(base, subject, limit, tag=tag))}">'
                   f"{esc(subject)}</a>")
    meta = [str(entry.get("id", "?")),
            f"session {short_session(entry.get('session')) if entry.get('session') else 'no session'}"
            f" ({entry.get('surface') or 'unknown'})"]
    if kind in ("handoff", "note") or entry.get("for_"):
        meta.append(f"for {for_label(entry.get('for_'))}")
    if kind == "note" and entry.get("note_status"):
        meta.append(f"status {entry['note_status']}")
    if entry.get("turns_from") is not None and entry.get("turns_to") is not None:
        meta.append(f"turns {entry['turns_from']} to {entry['turns_to']}")
    tags = [t for t in (entry.get("tags") or []) if t and t != subject]
    if tags:
        meta.append("tags: " + ", ".join(tags[:6]))
    kind_class = kind if kind in _PAGE_KINDS else "other"
    return (f'<article class="entry kind-{kind_class}"><div class="top">{"".join(top)}</div>'
            f'<div class="meta">{esc(" · ".join(meta))}</div>'
            f'<div class="text">{esc(str(entry.get("text", "")))}</div></article>')


def passage(text: str, at: int | None, limit: int, turn_id: str) -> str:
    """*text* whole when it fits in *limit*. Else the *limit* characters around offset *at*, where the search
    matched first (a quarter of them before it), cut at words; with nothing matched, the start. Either way,
    with how much was left out and the memory_search call that returns the whole turn."""
    if len(text) <= limit or at is None or not 0 <= at < len(text):
        return shortened(text, limit, turn_id, "turn")
    start = max(0, min(at - limit // 4, len(text) - limit))
    end = min(len(text), start + limit)
    if start > 0:
        space = text.find(" ", start, at)
        start = space + 1 if space != -1 else start
    if end < len(text):
        space = text.rfind(" ", at + 1, end)
        end = space if space != -1 else end
    shown = text[start:end].strip()
    return (("... " if start > 0 else "") + shown + (" ..." if end < len(text) else "")
            + f" ({len(text) - len(shown):,} more characters; memory_search {turn_id} for the whole turn)")


def turn_block(turn: Mapping[str, Any], *, now: datetime | None = None, full: bool = False) -> str:
    """One mirrored turn. A search hit shows, of the prompt and of the reply, the passage that matched
    (the start of one that did not match); with full=True, both whole."""
    where = "archived turn" if turn.get("archived") else "turn"
    turn_id = f"{turn.get('session')}#{turn.get('n')}"
    header = f"{turn_id}  {where} · {time_of(turn.get('created_at'))} ({age(turn.get('created_at'), now)})"
    if turn.get("model"):
        header += f" · {turn['model']} per its client"
    if turn.get("nokeep"):
        return header + "\n" + indent("marked by the user not to keep (#nokeep or #no-session): its text is not stored")
    matched = turn.get("first_match") or {}
    body = []
    for part in ("prompt", "reply"):
        text = str(turn.get(part) or "")
        if text:
            body.append(f"{part}: " + (text if full else passage(text, matched.get(part), TURN_PASSAGE, turn_id)))
    return header + "\n" + indent("\n".join(body) or "(empty)")


PIN_TEXT_CHARS = 80        # how much of a pin's text an opening shows on its line
PIN_TEXT_LEAST = 20        # shortened lines keep at least this much text; with less room they carry no text at all
PINS_WHOLE = "each whole: memory_recent with pinned, or memory_search with its id"


def pin_line(pin: Mapping[str, Any], chars: int) -> str:
    """One pin as an opening shows it: its id, kind, project and date, then the first *chars* characters of its
    text. With no *chars*, the id and the labels alone."""
    where = (pin.get("pin") or {}).get("project") or pin.get("subject")
    label = f"{pin['id']}  {pin['kind']}" + (f" · {where}" if where else "") + f" · {str(pin.get('created_at') or '')[:10]}"
    if chars <= 0:
        return label
    text = " ".join(str(pin.get("text") or "").split())
    return f"{label}: {text if len(text) <= chars else text[:chars - 1].rstrip() + '…'}"


def pins_section(pins: Sequence[Mapping[str, Any]], room: int, chars: int = PIN_TEXT_CHARS) -> str:
    """What an opening carries of the pins: every one of them, one line each. When they do not fit *room*
    characters, every line's text is shortened by the same amount, down to PIN_TEXT_LEAST characters; then every
    line carries no text, only its id, kind, project and date; then its id alone; and only then are pins left out,
    with how many and where to read them. So no pin is dropped while any line still holds text. The title says how
    many there are and where each one is whole."""
    if not pins:
        return "Pinned\n  none yet."
    title = f"Pinned: {len(pins)}, every one of them, one line each ({PINS_WHOLE})"

    def fits(lines: Sequence[str]) -> bool:
        return len(title) + sum(len(line) + 3 for line in lines) <= room

    for size in (*range(chars, PIN_TEXT_LEAST - 1, -1), 0):
        lines = [pin_line(pin, size) for pin in pins]
        if fits(lines):
            return "\n".join([title, *("  " + line for line in lines)])
    ids = [str(pin["id"]) for pin in pins]
    if fits(ids):
        return "\n".join([title, *("  " + line for line in ids)])
    shown = 0
    used = len(title) + 60
    while shown < len(ids) and used + len(ids[shown]) + 3 <= room:
        used += len(ids[shown]) + 3
        shown += 1
    return "\n".join([title, *("  " + line for line in ids[:shown]),
                      f"  (+{len(ids) - shown} more pinned: memory_recent with pinned)"])


class Budget:
    """Counts characters; a section adds whole entries until the budget is spent. A hard budget never goes
    past its limit, forced parts included: the Claude Code opening, which Claude Code saves to a file
    when it runs long, showing the session only its first 2 KB."""

    def __init__(self, limit: int, *, hard: bool = False):
        self.limit = limit
        self.hard = hard
        self.used = 0
        self.parts: list[str] = []
        self.trimmed = False      # something was left out for want of room
        self.shown: list[tuple[int, bool]] = []     # the last section's blocks that went in: (place, whole or brief)

    @property
    def left(self) -> int:
        return self.limit - self.used

    def add(self, text: str, *, force: bool = False) -> bool:
        if not text:
            return True
        cost = len(text) + 2
        if self.used + cost > self.limit and self.parts and (self.hard or not force):
            self.trimmed = True
            return False
        self.parts.append(text)
        self.used += cost
        return True

    def section(self, title: str, blocks: Iterable[str], *, empty: str | None = None,
                more_hint: str | None = None, force_first: bool = False, floor: int = 0,
                briefs: Iterable[str] | None = None, most: int | None = None) -> int:
        """Add a titled section; returns how many blocks were left out.

        The first *floor* blocks are always shown: whole while the budget lasts, then in their brief
        form (the matching item of *briefs*, when given), so a section is never only a count. At most
        *most* blocks are shown when it is given. A hard budget forces nothing: the title goes in with
        the first entry or not at all."""
        blocks = list(blocks)
        short = list(briefs) if briefs is not None else blocks
        self.shown = []
        if not blocks:
            if empty:
                self.add(f"{title}\n{indent(empty)}", force=True)
            return 0
        if not self.hard:
            self.add(title, force=True)
        shown = 0
        for i, block in enumerate(blocks):
            if most is not None and i >= most:
                break
            lead = f"{title}\n\n" if self.hard and i == 0 else ""
            if self.add(lead + block, force=(force_first and i == 0)):
                shown += 1
                self.shown.append((i, True))
            elif i < floor and self.add(lead + short[i], force=True):
                shown += 1
                self.shown.append((i, False))
            else:
                break
        left = len(blocks) - shown
        if left and (shown or not self.hard):
            hint = f" ({more_hint})" if more_hint else ""
            self.add(f"  (+{left} more{hint})", force=True)
        return left

    def render(self) -> str:
        return "\n\n".join(self.parts)


def trailer(store, session_id: str | None, surface: str | None = None) -> str:
    """The line every reply ends with: where this session stands against the journal."""
    now = utcnow()
    session = store.get_session(session_id) if session_id else None
    if session is None:
        from datetime import timedelta
        day_ago = (now - timedelta(hours=24)).strftime("%Y-%m-%dT%H:%M:%SZ")
        n = store.journal_count_since(day_ago)
        label = f"{n} journal entries in the last 24 h across sessions" if n != 1 else "1 journal entry in the last 24 h"
        return f"journal: {label} · no session (call memory_open)"
    last = store.journal_last_by_session(session["id"])
    first = f"last entry from this session {age(last['created_at'], now)}" if last else "no entries from this session yet"
    since = session.get("last_read_at") or session.get("started_at")
    new = store.journal_count_since(since, exclude_session=session["id"])
    second = f"{new} new from other sessions" if new != 1 else "1 new from another session"
    subject = f"subject {session['subject']}" if session.get("subject") else "no subject"
    return f"journal: {first} · {second} · {subject} · session {short_session(session['id'])}"


# ---------------------------------------------------------------------- failures you cannot miss

SERVICE_NAME = "Chronicle"      # the name the failure line starts with

_ATTEMPTS = re.compile(r"gave up after (\d+) attempts")


def short_reason(kind: str, error: str | None) -> str:
    """A failed job's cause in a few words, for the failure line: the cap, the credential gate, a spent chain, a
    refusal by every model, else the error's first words."""
    text = " ".join(str(error or "").split())
    low = text.lower()
    if "the cap is" in low or "the limit is" in low:
        return f"{kind} over the cap"
    if "contains what looks like" in low:
        return f"{kind} refused by the credential gate"
    spent = _ATTEMPTS.search(low)
    if spent:
        return f"{kind} gave up after {spent.group(1)} attempts"
    if "refused" in low:
        return f"{kind} refused"
    if not text:
        return f"{kind} failed"
    head = text[:60].rsplit(" ", 1)[0] if len(text) > 60 else text
    return f"{kind}: {head}"


def failure_line(store, now: datetime | None = None) -> str | None:
    """The line every memory_open reply and every session opening starts with while any job has failed and is not
    cleared: how many, by kind, the newest with its cause in a few words, and where the details are. None when no
    failure is open."""
    open_ = store.failed_open()
    count = int(open_["count"])
    if not count:
        return None
    now = now or utcnow()
    kinds = ", ".join(f"{n} {kind}" for kind, n in open_["by_kind"].items())
    newest = open_["newest"] or {}
    when = parse_iso(newest.get("done_at"))
    if when is None:
        date = "undated"
    else:
        date = f"{when.day} {when:%b}" + (f" {when.year}" if when.year != now.year else "")
    reason = short_reason(str(newest.get("kind") or "job"), newest.get("last_error"))
    return (f"{SERVICE_NAME}: {count} job{'s' if count != 1 else ''} failed and not cleared ({kinds}), newest {date}: "
            f"{reason}; details on /health.")


# ---------------------------------------------------------------------- the front page

FRONT_HANDOFFS = 6          # the newest handoff of each project, at most this many projects
FRONT_NOTES = 10            # the newest notes
FRONT_PIN_CHARS = 200       # of a pinned entry's text, under its project
FRONT_TAGS = ("posted", "type", "status")    # the approved tags an item shows: never a topic or a category


def _item_tags(item: Mapping[str, Any]) -> list[str]:
    """An item's approved tags, each one the journal page can filter by: posted, its type and its status."""
    return ["posted", f"type:{item['type']}", f"status:{item['status']}"]


def _project_pins(item: Mapping[str, Any], pins: Mapping[str, list[dict[str, Any]]]) -> list[dict[str, Any]]:
    """The pins shown under a posted project: those whose pin names the project it belongs to, or its name."""
    if item.get("type") != "project":
        return []
    names = {name for name in (item.get("subject"), str(item.get("name") or "").strip().lower()) if name}
    seen, out = set(), []
    for name in sorted(names):
        for entry in pins.get(name, []):
            if entry["id"] not in seen:
                seen.add(entry["id"])
                out.append(entry)
    return out


def _front_view(store) -> dict[str, Any]:
    """What both forms of the front page show, read once: the board's posted items (every item not closed), how
    many are closed, the pins by project, the newest handoff of each project and the newest notes."""
    return {"items": store.board_items(), "closed": store.board_counts()["closed"], "pins": store.pins_by_project(),
            "handoffs": store.journal_latest_handoffs_by_subject(limit=FRONT_HANDOFFS),
            "notes": store.journal_entries(kinds=["note"], limit=FRONT_NOTES)}


def _pin_line(entry: Mapping[str, Any]) -> str:
    kind = entry.get("kind") or entry.get("table")
    return f"{entry['id']}  {kind}: {shortened(str(entry.get('text') or ''), FRONT_PIN_CHARS, entry['id'], 'entry')}"


def front_page(store, now: datetime | None = None, base: str = "") -> str:
    """GET / as plain text: the front page. The board's posted items, each with its status, project, links and
    approved tags, the address of the journal entries filed under it, and under each posted project the entries
    pinned for it; then the newest handoff of each project and the newest notes. Read only: nothing on it changes
    the store, and no entry is marked read."""
    now = now or utcnow()
    view = _front_view(store)
    parts = ["# Chronicle front page",
             f"As of {time_of(iso(now))}. Read only. The journal: {_page_address(base, None, JOURNAL_PAGE_LIMIT)}"]
    lines = [board.title(view["items"])]
    for item in view["items"]:
        lines.append("  " + board.line(item))
        lines.append("    Tags: " + ", ".join(_item_tags(item)))
        lines.append(f"    Filed under it: {_page_address(base, None, JOURNAL_PAGE_LIMIT, tag='item:' + item['id'])}")
        pinned = _project_pins(item, view["pins"])
        if pinned:
            lines.append("    Pinned for it:")
            lines += ["      " + _pin_line(entry) for entry in pinned]
    if not view["items"]:
        lines.append("  Nothing is posted.")
    parts.append("\n".join(lines))
    parts.append("\n\n".join(["Latest handoffs, one per project"] + [journal_block(h, now=now, brief=True)
                                                                      for h in view["handoffs"]]
                             if view["handoffs"] else ["Latest handoffs, one per project: none yet."]))
    parts.append("\n\n".join(["Newest notes"] + [journal_block(n, now=now, brief=True) for n in view["notes"]]
                             if view["notes"] else ["Newest notes: none yet."]))
    return "\n\n".join(parts) + "\n"


# The board page's style and policy: the one style sheet every page shares, and so the journal page's policy.
FRONT_STYLE = look.STYLE
FRONT_CSP = look.policy("'none'")


def _link_html(link: Mapping[str, Any]) -> str:
    """One of an item's links: an address that starts with http or https is a link, any other one only words, so
    nothing on the page can run or fetch what a link holds."""
    esc = html.escape
    kind = "PR" if link["kind"] == "pr" else link["kind"]
    address = str(link.get("address") or "")
    shown = (f'<a href="{esc(address)}" rel="noreferrer">{esc(address)}</a>'
             if re.fullmatch(r"https?://[^\s\"'<>]+", address) else esc(address))
    return f"<li>{esc(kind)} {esc(str(link.get('title') or ''))}: {shown}</li>"


def counted(count: int, one: str, many: str | None = None) -> str:
    """A count as a page or a command says it, a count of one in the singular: "1 entry", "0 entries", "1,204 tags".
    The word for more than one is the word for one with an s, unless it is given. One helper for every page."""
    return f"{count:,} {one if count == 1 else one + 's' if many is None else many}"


def _filed_words(count: int) -> str:
    """How many journal entries are filed under an item, as a card says it: "1 entry filed under it"."""
    return f"{counted(count, 'entry', 'entries')} filed under it"


def _item_card(item: Mapping[str, Any], base: str, paint: Mapping[str, str],
               pins: Mapping[str, list[dict[str, Any]]], filed_count: int) -> str:
    """One posted item on the board page: its type, status and id; its name, a link to the journal entries filed
    under it; its description and links; its project and approved tags, each a link to the journal filtered by it,
    then how many entries are filed under it (*filed_count*), a link to them as well; and, under a posted
    project, the entries pinned for it."""
    esc = html.escape
    filed = _page_address(base, None, JOURNAL_PAGE_LIMIT, tag=f"item:{item['id']}")
    head = (f'<span class="kind">{esc(item["type"])}</span><span class="status">{esc(item["status"])}</span>'
            f'<span class="id">{esc(item["id"])}</span>')
    card = ['<article class="item">', f'<div class="head">{head}</div>',
            f'<a class="title" href="{esc(filed)}">{esc(item["name"])}</a>']
    if item.get("description"):
        card.append(f'<p class="desc">{esc(item["description"])}</p>')
    if item.get("links"):
        card.append("<ul>" + "".join(_link_html(link) for link in item["links"]) + "</ul>")
    tags = []
    if item.get("subject"):
        tags.append(f'<a class="subject {colors.css_class(paint.get(item["subject"]))}" '
                    f'href="{esc(_page_address(base, item["subject"], JOURNAL_PAGE_LIMIT))}">{esc(item["subject"])}</a>')
    tags += [f'<a class="chip" href="{esc(_page_address(base, None, JOURNAL_PAGE_LIMIT, tag=tag))}">{esc(tag)}</a>'
             for tag in _item_tags(item)]
    tags.append(f'<a class="filed" href="{esc(filed)}">{esc(_filed_words(filed_count))}</a>')
    card.append(f'<nav class="chips tags">{"".join(tags)}</nav>')
    pinned = _project_pins(item, pins)
    if pinned:
        card.append('<div class="pins"><span class="caps dim">Pinned for it</span><ul>'
                    + "".join(f"<li>{esc(_pin_line(entry))}</li>" for entry in pinned) + "</ul></div>")
    card.append("</article>")
    return "\n".join(card)


def _nothing_posted() -> str:
    """The board page's board when nothing is posted: the mark, and how to post, in a person's own words."""
    esc = html.escape
    return ('<div class="empty">'
            f'<div class="halo"><img src="{look.MARK}" alt="" width="115" height="156"></div>'
            '<div class="words"><p class="big">Nothing Is Posted Yet</p>'
            "<p>The board holds what you want every session to see first: an open decision, a task, a project, or a "
            "post for anything else. Nothing goes on it unless you ask. To post one, tell any session, in your own "
            "words:</p>"
            f'<p class="say">{esc(BOARD_SAY)}</p>'
            '<p class="dim">It then shows here, at the top of the journal, and at the start of every session, until '
            "you close it.</p></div></div>")


def front_page_html(store, now: datetime | None = None, base: str = "", zone: str = PAGE_ZONE) -> str:
    """GET / for a browser: the board, what front_page shows, in the look every page shares (look.py). Each posted
    item is a card (_item_card); with nothing posted, the board says how to post. Then the newest handoff of each
    project and the newest notes, as the journal page shows them. No form and no script: it only reads."""
    now = now or utcnow()
    tz = _page_zone(zone)
    esc = html.escape
    view = _front_view(store)
    paint = store.subject_colors()
    items = view["items"]
    count = f"{len(items):,} open" + (f", {view['closed']:,} closed and kept on record" if view["closed"] else "")
    out = [*look.head("Chronicle board"), "<body>", '<div class="wrap">', look.header(base, "board"), "<header>",
           '<p class="eyebrow">Bulletin board</p>', "<h1>What Every Session Sees First</h1>",
           '<p class="summary">Your open decisions, tasks, projects and posts. A session changes this board only when '
           "you ask it to, in your own words.</p>",
           f'<p class="asof">As of {esc(_local_stamp(now, tz, now))}. Read only.</p>', "</header>", "<main>",
           '<section class="board" aria-label="The board">',
           f'<div class="board-top"><span class="caps gold">Posted</span><span class="dim">{esc(count)}</span></div>']
    if items:
        out += ['<div class="items">', *(_item_card(item, base, paint, view["pins"],
                                                    store.journal_count(tag=f"item:{item['id']}")) for item in items),
                "</div>"]
    else:
        out.append(_nothing_posted())
    out.append("</section>")
    out.append("<h2>Latest Handoffs, One per Project</h2>")
    out += ([_entry_card(h, now, base, JOURNAL_PAGE_LIMIT, paint, tz) for h in view["handoffs"]]
            or ['<p class="none">None yet. When a session hands its work on, the newest handoff of each project shows '
                "here.</p>"])
    out.append("<h2>Newest Notes</h2>")
    out += ([_entry_card(n, now, base, JOURNAL_PAGE_LIMIT, paint, tz) for n in view["notes"]]
            or ['<p class="none">None yet. A note one session leaves for another shows here, with its status.</p>'])
    out += ["</main>", look.footer(), "</div>", "</body>", "</html>"]
    return "\n".join(out) + "\n"
