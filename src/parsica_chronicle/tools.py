"""The eight tools: schemas, descriptions and handlers. The working page's two tools, memory_current_read and
memory_current_write, were retired in store layout 15: the journal does their job, and the pages they wrote stay
in the store as history.

Every reply is plain text the model reads, ending with the trailer line.
Every write returns the new id. Text over a cap is rejected with the count in
the message, never cut. A write without a source fails.

A write may carry the search metadata its own session wrote for it: gist,
keywords and search_queries, stored with the entry. With the background work
off (the default) that is how an entry gets them, so the tools ask for them and
a write that came with none says so. With it on, the worker writes them and the
tools do not mention them (tool_specs, instructions).
"""

from __future__ import annotations

import copy
import logging
import re
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Callable, Iterable, Mapping, Sequence

from . import board, categories, colors, enrich, linkcheck, linkrules, pinrule
from .config import Config
from .engine import Engine, Filters
from .engine.ranker import is_dormant
from .gates import find_repeat, first_credential, flatten, nearest_below_bar, normalize
from .mcp_http import Connection
from .render import (
    BRIEF_RECORD_CHARS, FOCUS_LINE, NEIGHBOR_CHARS, SECTION_FLOOR, Budget, counted, failure_line, indent,
    journal_block, narrowed, pins_section, record_block, refused_entry, shortened, shown_whole, trailer, turn_block,
)
from .store import (
    ENTRY_ID, EXACT_MARK, JOURNAL_KINDS, LINK_BASIS_MAX, POSTED_TAG, RECORD_KINDS, SEATS, SOURCES, PinStale, PinTaken,
    PinWords, Store, StoreError, addressed_to, for_label, iso, model_name, parse_iso, seat_word, short_session,
    tag_filter, utcnow, words_held,
)

log = logging.getLogger("parsica_chronicle.tools")

JOURNAL_CAPS = {"checkpoint": 2000, "handoff": 8000, "note": 2000}
LINK_TOOL_KINDS = ("supports", "challenges")    # what a session links with memory_link; the rule proposes the rest
LINKS_SHOWN = 3                                 # live links a search hit lists, newest first
# How a link reads from each of its two entries: from the one that makes the claim, and from the one it is about.
LINK_WORDS = {
    "updates": ("updates", "updated by"),
    "challenges": ("challenges", "challenged by"),
    "related": ("related to", "related to"),
    "supports": ("supports", "supported by"),
    "summarizes": ("summarizes", "summarized by"),
}
OPEN_BUDGET = 8000
PINS_OPEN_ROOM = 6000     # the pins in memory_open, on top of OPEN_BUDGET: past it their lines are shortened evenly
NOTES_WINDOW_HOURS = 48   # notes older than this are history: journal_read with since, or memory_search
JOURNAL_BUDGET = 6000
SEARCH_BUDGET = 9000
RECENT_BUDGET = 8000

INGEST_ON = ("Ingest is on for this session: after each checkpoint, the server writes records from its mirrored "
             "turns, tagged auto.")
INGEST_OFF = ("Ingest is off for this session: its mirrored turns still feed checkpoints, but no records are written "
              "from them.")
INGEST_KEPT = ("Ingest is {state} for this session, and kept for later: the background work is off on this server, so "
               "it writes no checkpoints and no records from mirrored turns.")
INGEST_NO_COPIES = ("Ingest is {state} for this session, and kept for later: this server keeps no conversation copies, "
                    "so it has no turns to write checkpoints or records from.")
NOT_DESCRIBED = ("No gist, keywords or search_queries came with it, so a search can match only its own words. Pass "
                 "them with the next write.")

ANCHOR_SHAPE = re.compile(r"^CLAIM:\s*\S.*?=>\s*OUTCOME:\s*\S", re.IGNORECASE | re.DOTALL)
_ID = re.compile(r"^[rj]_[0-9a-f]{10}$")
_TURN_ID = re.compile(r"^(?P<session>[^\s#]{1,80})#(?P<n>[0-9]{1,9})$")   # a mirrored turn: <session>#<n>
_SINCE = re.compile(r"^(\d+)\s*([mhd])$")


class ToolError(Exception):
    """A tool refused the call. The message is shown to the model as the result."""


@dataclass
class ToolContext:
    store: Store
    engine: Engine
    config: Config
    surface_hint: str | None = None
    seat: str | None = None
    connection: Connection | None = None    # the MCP connection the call came on, when it came over MCP


# ---------------------------------------------------------------------- argument helpers

def _str(args: Mapping[str, Any], key: str, *, required: bool = False, max_len: int | None = None) -> str | None:
    value = args.get(key)
    if value is None or (isinstance(value, str) and value.strip() == ""):
        if required:
            raise ToolError(f"{key} is required")
        return None
    if not isinstance(value, str):
        value = str(value)
    value = value.strip()
    if max_len is not None and len(value) > max_len:
        raise ToolError(f"{key} is {len(value):,} characters; the limit is {max_len:,}")
    return value


def _int(args: Mapping[str, Any], key: str, default: int, *, low: int = 1, high: int = 200) -> int:
    value = args.get(key)
    if value is None or value == "":
        return default
    try:
        number = int(value)
    except (TypeError, ValueError) as exc:
        raise ToolError(f"{key} must be a whole number") from exc
    return max(low, min(high, number))


def _bool(args: Mapping[str, Any], key: str, default: bool) -> bool:
    value = args.get(key)
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        if value.strip().lower() in {"1", "true", "yes", "on"}:
            return True
        if value.strip().lower() in {"0", "false", "no", "off", ""}:
            return False
    raise ToolError(f"{key} must be true or false")


def _list(args: Mapping[str, Any], key: str, *, lower: bool = True, max_items: int = 12, max_len: int = 80) -> list[str]:
    value = args.get(key)
    if value is None:
        return []
    if isinstance(value, str):
        value = [v for v in re.split(r"[,\n]", value)]
    if not isinstance(value, (list, tuple)):
        raise ToolError(f"{key} must be a list of strings")
    out: list[str] = []
    for item in value:
        text = str(item).strip().lstrip("#")
        if lower:
            text = text.lower()
        if text and text not in out:
            out.append(text[:max_len])
    return out[:max_items]


def _refuse_posted(tags: Sequence[str]) -> None:
    """The word posted is reserved: as a filter it means the entries filed under an item still on the board, so no
    new write carries it as a tag. Entries that carry it from before are still reached, with = in front of it."""
    if POSTED_TAG in tags:
        raise ToolError(f'the tag "{POSTED_TAG}" is reserved: as a filter it means the entries filed under an item '
                        "on the board, which an entry joins with the tag item:<id>. Leave it off; nothing was "
                        "written")


def _string_list(args: Mapping[str, Any], key: str, split: str) -> list[Any] | None:
    """A list-of-strings argument as a list: a list as it came, one string cut at *split*. None when absent."""
    value = args.get(key)
    if value is None:
        return None
    if isinstance(value, str):
        return re.split(split, value)
    if isinstance(value, (list, tuple)):
        return list(value)
    raise ToolError(f"{key} must be a list of strings")


def _metadata(ctx: ToolContext, args: Mapping[str, Any]) -> dict[str, Any] | None:
    """The search metadata a session gives with its own write: gist, keywords and search_queries, each optional,
    cut to the ranges a model's are cut to (enrich.from_session). Every field passes the credential gate, as it
    came and as it is stored. None when the session gave none."""
    gist = args.get("gist")
    if gist is not None and not isinstance(gist, str):
        raise ToolError("gist must be a string")
    written = enrich.from_session(gist, _string_list(args, "keywords", r"[,\n]"),
                                  _string_list(args, "search_queries", r"\n"))
    _refuse_credentials(ctx.config.tokens,
                        *((name, [args.get(name), (written or {}).get(name)]) for name in enrich.SESSION_FIELDS))
    return written


def _described(written: Mapping[str, Any]) -> str:
    """How a reply names the metadata stored with a write: "a gist, 9 keywords, 3 search queries"."""
    keywords, queries = len(written["keywords"]), len(written["search_queries"])
    parts = ["a gist"] if written["gist"] else []
    if keywords:
        parts.append(f"{keywords} keyword{'s' if keywords != 1 else ''}")
    if queries:
        parts.append(f"{queries} search quer{'ies' if queries != 1 else 'y'}")
    return ", ".join(parts)


# How many of the projects a note reaches journal_write's reply names; past it, it counts the rest.
REACH_PROJECTS = 10


def _listed(items: Sequence[str]) -> str:
    """Words in a list as a sentence says them: "a", "a and b", "a, b and c"."""
    return items[0] if len(items) == 1 else ", ".join(items[:-1]) + " and " + items[-1]


def _reach_said(reach: Mapping[str, Any]) -> str:
    """journal_write's words on who a note reaches (Store.note_reach), with no stop at the end: "It reaches session
    5a4b3c2d (Claude Code on alpha); the sessions on lantern-guard", or, when its label names nothing the server knows,
    that plainly, with what the field takes."""
    if reach["everyone"]:
        return "It reaches every session"
    parts = []
    if reach["surface"]:
        word = reach["surface"]
        parts.append(f"every {SEATS[word]} session" if word in SEATS else f"every session opened as {word}")
    for found in reach["sessions"]:
        surface = seat_word(found.get("surface"))
        where = f" on {found['subject']}" if found.get("subject") else " with no project"
        parts.append(f"session {short_session(found['id'])} ({SEATS.get(surface, surface)}{where})")
    projects = list(reach["projects"])
    if projects:
        named = projects[:REACH_PROJECTS]
        rest = len(projects) - len(named)
        parts.append("the sessions on " + _listed(named + ([counted(rest, "more project")] if rest else [])))
    if not parts:
        return ("The label names no session, surface or project the server knows, so the note reaches no session "
                "now. The for field takes all, a surface, a session id or the eight characters a listing prints for "
                "one, or a project by its whole name")
    return "It reaches " + "; ".join(parts)


def _since(args: Mapping[str, Any], key: str = "since") -> str | None:
    raw = _str(args, key)
    if raw is None:
        return None
    m = _SINCE.match(raw.lower())
    if m:
        amount, unit = int(m.group(1)), m.group(2)
        delta = {"m": timedelta(minutes=amount), "h": timedelta(hours=amount), "d": timedelta(days=amount)}[unit]
        return iso(utcnow() - delta)
    parsed = parse_iso(raw if "T" in raw or len(raw) > 10 else raw + "T00:00:00Z")
    if parsed is None:
        raise ToolError(f"{key} must be an ISO time (2026-01-15 or 2026-01-15T12:00:00Z) or a span like 7d, 12h, 30m")
    return iso(parsed)


def _kinds(args: Mapping[str, Any], allowed: tuple[str, ...], key: str = "kinds") -> tuple[str, ...]:
    kinds = tuple(_list(args, key))
    bad = [k for k in kinds if k not in allowed]
    if bad:
        raise ToolError(f"unknown {key}: {', '.join(bad)}; choose from {', '.join(allowed)}")
    return kinds


def _session(ctx: ToolContext, args: Mapping[str, Any]) -> dict[str, Any] | None:
    session_id = _str(args, "session")
    if not session_id:
        return None
    session = ctx.store.get_session(session_id)
    if session is not None:
        ctx.store.touch_session(session_id)
    return session


MODEL_SHAPE = "up to 200 letters, digits and . _ : / @ + [ ] -, with no spaces"


def _model(ctx: ToolContext, args: Mapping[str, Any]) -> tuple[str | None, str]:
    """The model a call names, as the store keeps it, and a line for the reply when the name could not be kept. A
    model is never a reason to refuse a write: a name that is not a model's, or that looks like a credential, is
    left off and the reply says so."""
    raw = args.get("model")
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        return None, ""
    name = model_name(raw)
    if name is None:
        return None, f"\nmodel not recorded: a model's name is {MODEL_SHAPE}."
    if first_credential([("model", [raw, name])], ctx.config.tokens):
        return None, "\nmodel not recorded: it looks like a credential."
    return name, ""


def _writer_fields(ctx: ToolContext, session: Mapping[str, Any] | None, model: str | None = None) -> dict[str, Any]:
    """Who writes: the session, its surface and seat, and the model with how that is known: named on this write,
    else the one its session named at memory_open or its client reported, else none."""
    surface = (session or {}).get("surface") or ctx.surface_hint or "unknown"
    how = "write" if model else None
    if not model and session and session.get("model"):
        model, how = session["model"], session.get("model_from")
    return {
        "session": session["id"] if session else f"unknown-{surface}",
        "surface": surface,
        "seat": (session or {}).get("seat") or ctx.seat,
        "model": model,
        "model_from": how,
    }


def _model_line(session: Mapping[str, Any], named: str | None) -> str:
    """The opener's line about the session's model."""
    model = session.get("model")
    if not model:
        return ("This session's model is not known. Pass model, the model you are (for example claude-opus-5-5), to "
                "memory_open or with a write, so what you write carries it.")
    carries = "everything this session writes carries it, unless a write names another."
    if session.get("model_from") == "client":
        line = f"Model: {model}, as your client reported it; {carries}"
        if named and named != model:
            line += f" The model you named, {named}, goes on an entry when you pass it with that write."
        return line
    return f"Model: {model}, as you said; {carries}"


def _passes(rec: Mapping[str, Any], filters: Filters) -> bool:
    """Whether a record satisfies the search filters (used for neighbors, which the SQL did not filter)."""
    if rec.get("system"):
        return False
    if filters.source and rec.get("source") != filters.source:
        return False
    record_kinds = [k for k in filters.kinds if k in RECORD_KINDS]
    if record_kinds and rec.get("kind") not in record_kinds:
        return False
    if filters.subject and rec.get("subject") != filters.subject:
        return False
    if filters.tags and not set(filters.tags) & {str(t).lower() for t in rec.get("tags") or []}:
        return False
    if filters.categories and not set(filters.categories) & set(rec.get("categories") or []):
        return False
    if filters.since and (rec.get("created_at") or "") < filters.since:
        return False
    if filters.pinned and not rec.get("pinned"):
        return False
    return True


def _refuse_credentials(secrets: Iterable[str], *fields: tuple[str, Any]) -> None:
    """The credential gate for every field a write stores; the refusal names the field.

    Each field is (name, value), the value raw as it came and as it will be
    stored; *secrets* are the server's own tokens.
    """
    found = first_credential(fields, secrets)
    if found:
        field, label = found
        raise ToolError(f"refused: the {field} field contains what looks like {label}; nothing was written. "
                        "Store a reference to where the secret lives, never the secret.")


# ---------------------------------------------------------------------- the tools

# What a narrowed read (render.narrowed) with no project says in place of its project's entries.
NO_PROJECT_CONTEXT = "No subject is set; automatic project context is empty."
# Focus mode (render.narrowed), switched by memory_open: refused with no project, and said when it goes off.
FOCUS_NEEDS_PROJECT = ("focus mode keeps a session to its own project, and this session has none: call memory_open "
                       "with subject (the project) and focus=true; nothing was changed")
FOCUS_OFF = "Focus mode is off: this session reads every project again."


def _handoff_sections(store: Store, budget: Budget, subject: str | None, now, *, only_subject: bool = False) -> None:
    """The latest handoff for this subject in full, then the latest of each other subject in brief.
    With no subject: one per subject, newest first, the newest in full."""
    if subject:
        own = store.journal_latest_handoff(subject)
        budget.section(
            f"Latest handoff for {subject}", [journal_block(own, now=now)] if own else [],
            empty=f"none for {subject} yet. A session on it that is ending writes one with journal_write(kind=\"handoff\").",
            force_first=True,
        )
        if not only_subject:
            others = store.journal_latest_handoffs_by_subject(limit=3, exclude_subject=subject)
            budget.section("Latest handoffs on other subjects", [journal_block(h, now=now, brief=True) for h in others],
                           floor=SECTION_FLOOR)
        return
    if only_subject:
        budget.add(NO_PROJECT_CONTEXT)
        return
    handoffs = store.journal_latest_handoffs_by_subject(limit=4)
    if not handoffs:
        budget.section("Latest handoffs", [],
                       empty="none yet. The first seat to run out writes one with journal_write(kind=\"handoff\").")
        return
    blocks = [journal_block(handoffs[0], now=now)] + [journal_block(h, now=now, brief=True) for h in handoffs[1:]]
    budget.section("Latest handoffs, one per subject, newest first (pass subject to memory_open to get yours in full)",
                   blocks, force_first=True, floor=SECTION_FLOOR)


# The five surfaces as every caller is told them: the word to pass, and the name it stands for.
SURFACE_CHOICES = ("codex (Codex), chatgpt (GPT Chat), work (GPT Work), chat (Claude Chat) or code (Claude Code); "
                   "the name works too")

# The surfaces a client's own name pins down (mcp_http.surface_from_client). Where it does, the name decides, as the
# spec has it (section Tools, "Surface"): a client named for Claude Code is Claude Code, one named for Codex is Codex.
# Other names give only a family: a connector added on claude.ai serves Claude Code as well as Claude Chat, and the
# ChatGPT connector, with the OAuth door behind it, serves GPT Chat, GPT Work and Codex alike. There the session's own
# word decides, and the family's word stands when it gives none.
_NAMED_BY_CLIENT = ("code", "codex")


def _surface_for(ctx: ToolContext, stated: str | None) -> str:
    """The surface a session is opened as: the client's name where it names one surface, else the surface the
    session states (its word or its name), else the door's hint, else unknown."""
    hint = ctx.surface_hint
    if hint in _NAMED_BY_CLIENT:
        return hint
    if stated:
        return seat_word(stated)
    return seat_word(hint) if hint else "unknown"


def memory_open(ctx: ToolContext, args: Mapping[str, Any]) -> str:
    store = ctx.store
    # Both are stored on the session, so they pass the gate, raw and as stored, before a session is
    # touched, minted or changed.
    subject_arg = (_str(args, "subject", max_len=60) or "").lower() or None
    surface_raw = args.get("surface")
    _refuse_credentials(ctx.config.tokens, ("subject", [args.get("subject"), subject_arg]),
                        ("surface", [surface_raw, str(surface_raw or "").strip().lower()]))
    ingest = None if args.get("ingest") is None else _bool(args, "ingest", True)
    focus = None if args.get("focus") is None else _bool(args, "focus", False)
    model, model_note = _model(ctx, args)          # never stored when it fails its checks, so never refused

    def stated() -> str | None:
        """The surface argument, read only when it is about to be stored."""
        value = _str(args, "surface", max_len=20)
        if value:
            _refuse_credentials(ctx.config.tokens, ("surface", [seat_word(value)]))
        return value

    session = _session(ctx, args)
    if focus and not subject_arg and not (session or {}).get("subject"):
        raise ToolError(FOCUS_NEEDS_PROJECT)
    if session is None:
        asked = _str(args, "session", max_len=40)
        session = store.mint_session(_surface_for(ctx, stated()), ctx.seat)
        opened = f"Session {session['id']} ({session['surface']}), new. Pass session=\"{session['id']}\" on every call."
        if asked:
            opened += f" (The session {asked} you asked to resume is not in the store, so this is a new one.)"
    else:
        if (session.get("surface") or "unknown") == "unknown":           # opened before it could say: say it now
            surface = _surface_for(ctx, stated())
            if surface != "unknown":
                store.set_session_surface(session["id"], surface)
                session["surface"] = surface
        opened = f"Session {session['id']} ({session['surface']}), resumed. Pass session=\"{session['id']}\" on every call."
    if model:
        session = store.set_session_model(session["id"], model, "open") or session

    # A Codex session reads what a Claude Code one reads, and naming another project switches what this opening is
    # about, for both. A session with a project keeps it (a Codex session's hooks are registered with it); one with
    # none, a Codex session in a cloud /workspace among them, takes the one named.
    subject = subject_arg or session.get("subject") or None
    if subject and not session.get("subject"):
        store.set_session_subject(session["id"], subject)
        session["subject"] = subject
    if focus is not None:
        store.set_focus(session["id"], focus)
        session["focus_on"] = 1 if focus else 0
    # Focus mode (render.narrowed), off unless the session turned it on: each read keeps to the project it is about.
    # Naming another project in a focused session answers about that one, kept to it, and the session keeps its own,
    # as journal_read with subject does. The focus line names the session's own project, the one its later reads
    # keep to, not the one this call names.
    scoped = narrowed(session)
    label = f"subject {subject}" if subject else "no subject"
    opened = opened.replace("), new.", f", {label}), new.").replace("), resumed.", f", {label}), resumed.")
    if scoped and session.get("subject"):
        opened += "\n" + FOCUS_LINE.format(subject=session["subject"])
    elif focus is False:
        opened += "\n" + FOCUS_OFF
    if ingest is not None:
        store.set_ingest(session["id"], ingest)
        if not ctx.config.background:
            opened += "\n" + INGEST_KEPT.format(state="on" if ingest else "off")
        elif not ctx.config.conversation_copies:
            opened += "\n" + INGEST_NO_COPIES.format(state="on" if ingest else "off")
        else:
            opened += "\n" + (INGEST_ON if ingest else INGEST_OFF)
            if session.get("surface") not in ("code", "codex"):
                opened += " Only Claude Code and Codex hook sessions have mirrored turns, so for this session the switch changes nothing."
    elif not session.get("ingest_on") and ctx.config.background and ctx.config.conversation_copies:
        opened += "\nIngest is off for this session; memory_open with ingest=true turns it back on."
    if (session.get("surface") or "unknown") == "unknown":
        opened += (f"\nYour surface is not known, so what you write shows as unknown on the journal page. Call memory_open "
                   f"again with session=\"{session['id']}\" and surface set to yours: {SURFACE_CHOICES}.")
    opened += "\n" + _model_line(session, model) + model_note

    now = utcnow()
    # Every pin, in every opening, whatever the session's project: a pin is an instruction for every session. They
    # come on top of the budget, so they take no room from the rest.
    pins = [pin for pin in store.pins_now() if not pin.get("superseded_by")]
    pinned_lines = pins_section(pins, PINS_OPEN_ROOM)
    budget = Budget(OPEN_BUDGET + len(pinned_lines) + 2)
    line = failure_line(store, now)      # first, while any job has failed and is not cleared
    if line:
        budget.add(line, force=True)
    budget.add(opened, force=True)
    _board_section(store, budget, subject, scoped=scoped)
    _handoff_sections(store, budget, subject, now, only_subject=scoped)

    # Past the budget, every section still shows its first SECTION_FLOOR entries in brief: a count
    # alone hides what is there, and a reader acts on what it can see.
    notes = (store.journal_notes_for(session, iso(now - timedelta(hours=NOTES_WINDOW_HOURS)), limit=6,
                                     subject=subject if scoped else None) if subject or not scoped else [])
    budget.section("Notes for you", [journal_block(n, now=now) for n in notes], more_hint="journal_read",
                   floor=SECTION_FLOOR, briefs=[journal_block(n, now=now, brief=True) for n in notes])
    store.stamp_seen(shown_whole(notes, budget), session)      # the notes put whole into this reply: seen

    checkpoints = (store.journal_entries(kinds=["checkpoint"], limit=5, subject=subject if scoped else None)
                   if subject or not scoped else [])
    checkpoint_title = "Recent checkpoints for this subject" if scoped else "Recent checkpoints, all sessions"
    budget.section(checkpoint_title, [journal_block(c, now=now) for c in checkpoints],
                   empty="none yet.", more_hint="journal_read",
                   floor=SECTION_FLOOR, briefs=[journal_block(c, now=now, brief=True) for c in checkpoints])

    budget.add(pinned_lines, force=True)

    recent = (store.records_recent(limit=10, exclude_ids=[pin["id"] for pin in pins if pin["table"] == "record"],
                                   auto_last=True,
                                   subject=subject if scoped else None) if subject or not scoped else [])
    budget.section("Recent records", [record_block(r, now=now) for r in recent], empty="none yet.",
                   more_hint="memory_recent",
                   floor=SECTION_FLOOR, briefs=[record_block(r, now=now, brief=True) for r in recent])

    store.mark_session_read(session["id"])
    return budget.render() + "\n\n" + trailer(store, session["id"])


def _board_section(store: Store, budget: Budget, subject: str | None, *, scoped: bool = False) -> None:
    """The bulletin board's open items, pinned first (board.py); nothing when it holds none. Every project's, or
    narrowed (*scoped*, render.narrowed), only *subject*'s, and none at all with no subject."""
    if scoped and not subject:
        return
    items = store.board_items(subject=subject if scoped else None)
    if items:
        budget.section(board.title(items), [board.line(i) for i in items], more_hint="journal_read",
                       floor=SECTION_FLOOR, briefs=[board.line(i, brief=True) for i in items])
        budget.add(board.BOARD_HINT)


def _tag_read(ctx: ToolContext, args: Mapping[str, Any], session: Mapping[str, Any] | None, tag: str) -> str:
    """journal_read with a tag: the entries that carry it, and for item:<id> the item's own record first."""
    store = ctx.store
    kinds = _kinds(args, JOURNAL_KINDS)
    limit = _int(args, "limit", 12, high=50)
    subject = (_str(args, "subject", max_len=60) or "").lower() or None
    now = utcnow()
    budget = Budget(JOURNAL_BUDGET)
    prefix, _, value = tag.partition(":")
    item = store.board_item(value) if prefix == "item" else None
    if item:
        record = [board.line(item)] + [board.change_line(c) for c in store.board_changes(value)]
        budget.section(f"Board item {value}" + (" (closed, so off the board)" if item.get("closed_at") else ""),
                       record, force_first=True)
    entries = store.journal_entries(kinds=list(kinds) or None, session=_str(args, "session_filter", max_len=40),
                                    since=_since(args), limit=limit, subject=subject, tag=tag)
    named = (f"tagged {tag[len(EXACT_MARK):]} (the tag itself)" if tag.startswith(EXACT_MARK)
             else "filed under items on the board" if tag == POSTED_TAG else f"tagged {tag}")
    budget.section(f"Entries {named}, newest first", [journal_block(e, now=now) for e in entries],
                   empty="none yet.", more_hint="raise limit or narrow with since",
                   floor=SECTION_FLOOR, briefs=[journal_block(e, now=now, brief=True) for e in entries])
    if session:
        # A read by tag stamps a note it gives whole when the note is for this session, as a read by kind does; the
        # server's own check leaves out the note's writer.
        mine = {e["id"] for e in entries if e.get("kind") == "note" and addressed_to(e.get("for_"), session)}
        store.stamp_seen([entry_id for entry_id in shown_whole(entries, budget) if entry_id in mine], session)
        store.mark_session_read(session["id"])
    return budget.render() + "\n\n" + trailer(store, session["id"] if session else None)


def journal_read(ctx: ToolContext, args: Mapping[str, Any]) -> str:
    store = ctx.store
    session = _session(ctx, args)
    try:                                       # read as a write keeps a tag; = in front: the tag exactly as stored
        tag = tag_filter(_str(args, "tag"))
    except ValueError as exc:
        raise ToolError(f"tag: {exc}") from exc
    if tag:
        return _tag_read(ctx, args, session, tag)
    kinds = _kinds(args, JOURNAL_KINDS)
    since = _since(args)
    only_session = _str(args, "session_filter", max_len=40)
    for_me = _bool(args, "for_me", True)
    limit = _int(args, "limit", 12, high=50)
    subject = (_str(args, "subject", max_len=60) or "").lower() or (session or {}).get("subject") or None
    scoped = narrowed(session)                 # focus mode, off unless the session turned it on, as in memory_open
    apart = scoped and not subject             # narrowed with no project: nothing of any project, as in memory_open
    now = utcnow()
    budget = Budget(JOURNAL_BUDGET)
    _board_section(store, budget, subject, scoped=scoped)

    if apart:
        budget.add(NO_PROJECT_CONTEXT, force=True)
    elif not kinds or "handoff" in kinds:
        handoff = store.journal_latest_handoff(subject)
        title = f"Latest handoff for {subject}" if subject else "Latest handoff"
        if handoff and (not since or handoff["created_at"] >= since):
            budget.section(title, [journal_block(handoff, now=now)], force_first=True)
        elif not kinds:
            budget.add(f"{title}: none yet.", force=True)

    seen: list[str] = []
    above: set[str] = set()
    if for_me and session and (not kinds or "note" in kinds):
        notes = (store.journal_notes_for(session, since or iso(now - timedelta(hours=NOTES_WINDOW_HOURS)), limit=8,
                                         subject=subject if scoped else None) if subject or not scoped else [])
        budget.section("Notes for you", [journal_block(n, now=now) for n in notes],
                       more_hint='journal_read with kinds ["note"]', floor=SECTION_FLOOR,
                       briefs=[journal_block(n, now=now, brief=True) for n in notes])
        seen += shown_whole(notes, budget)
        above = {notes[place]["id"] for place, _whole in budget.shown}

    # Each entry once in a reply: a note given above, as one for this session, is not listed again below. And every
    # note shows the status it had before this reply: the seen stamps go in after the reply is built.
    entry_kinds = list(kinds) if kinds else ["checkpoint"]
    entries = [] if apart else [e for e in store.journal_entries(kinds=entry_kinds, session=only_session, since=since,
                                                                 limit=limit, subject=subject) if e["id"] not in above]
    title = "Checkpoints, newest first" if not kinds else "Entries, newest first"
    budget.section(title, [journal_block(e, now=now) for e in entries], empty="none match.",
                   more_hint="raise limit or narrow with since",
                   floor=SECTION_FLOOR, briefs=[journal_block(e, now=now, brief=True) for e in entries])

    if session:
        # A read by kind stamps a note it gives whole when the note is for this session, as "Notes for you" does.
        mine = {e["id"] for e in entries if e.get("kind") == "note" and addressed_to(e.get("for_"), session)}
        seen += [entry_id for entry_id in shown_whole(entries, budget) if entry_id in mine]
        store.stamp_seen(seen, session)
        store.mark_session_read(session["id"])
    return budget.render() + "\n\n" + trailer(store, session["id"] if session else None)


def journal_write(ctx: ToolContext, args: Mapping[str, Any]) -> str:
    store = ctx.store
    session = _session(ctx, args)
    kind = (_str(args, "kind", required=True) or "").lower()
    if kind not in JOURNAL_KINDS:
        raise ToolError(f"kind must be checkpoint, handoff or note, got {kind!r}")
    text = _str(args, "text", required=True) or ""
    cap = JOURNAL_CAPS[kind]
    if len(text) > cap:
        raise ToolError(f"rejected: the {kind} is {len(text):,} characters, the cap is {cap:,} "
                        f"({len(text) - cap:,} over); nothing was written")
    _refuse_credentials(ctx.config.tokens, ("text", text))
    tags = _list(args, "tags")
    _refuse_posted(tags)
    for_ = _str(args, "for", max_len=60)
    subject = (_str(args, "subject", max_len=60) or "").lower() or (session or {}).get("subject") or None
    _refuse_credentials(ctx.config.tokens, ("tags", [args.get("tags"), tags]), ("subject", [args.get("subject"), subject]),
                        ("for", [args.get("for"), for_]))
    # Reserved tags (board.py): item:, type: and status: are held to the board; one that fits nothing is left off,
    # and the entry is written either way. A reserved tag never names the subject.
    named = {}
    for tag in tags:
        prefix, _, value = tag.partition(":")
        if prefix == "item" and board.ITEM_ID.fullmatch(value):
            found = store.board_item(value)
            if found:
                named[value] = found
    tags, dropped = board.check_tags(tags, named)
    if not subject:
        subject = board.first_subject(tags)
    written = _metadata(ctx, args)
    turns = args.get("turns")
    turns_from = turns_to = None
    if isinstance(turns, Mapping):
        try:
            turns_from = int(turns.get("from")) if turns.get("from") is not None else None
            turns_to = int(turns.get("to")) if turns.get("to") is not None else None
        except (TypeError, ValueError) as exc:
            raise ToolError("turns must be {from: number, to: number}") from exc
    model, model_note = _model(ctx, args)
    fields = _writer_fields(ctx, session, model)
    entry_id, stamp = store.insert_journal(
        kind=kind, text=text, tags=tags, for_=for_ if kind in ("note", "handoff") else None, subject=subject,
        session=fields["session"], surface=fields["surface"], seat=fields["seat"],
        turns_from=turns_from, turns_to=turns_to, enrichment=written,
        model=fields["model"], model_from=fields["model_from"], infer_subject=False,
        enrich=ctx.config.background,                       # the worker writes gist, keywords and the rest
    )
    entry = store.get_journal(entry_id) or {}
    reply = f"{kind} {entry_id} written at {stamp} by session {short_session(fields['session'])}"
    if fields["model"]:
        reply += f" as {fields['model']}"
    if entry.get("subject"):
        reply += f", subject {entry['subject']}"
    if kind in ("note", "handoff"):
        reply += f", for {for_label(for_)}"
    if written:
        reply += f", with {_described(written)}"
    if kind == "note":
        reply += ". " + _reach_said(store.note_reach(for_))     # who it reaches, by the rules the reads use
    if kind == "handoff" and not entry.get("subject"):
        reply += ". It has no subject, so it shows under the general heading; pass subject or a project tag next time."
    if session is None:
        reply += ". No session was given; call memory_open and pass its session id so the journal knows who wrote this."
    if dropped:
        reply += ". Reserved tags left off: " + "; ".join(dropped) + ". The entry was written without them"
    reply += model_note
    if not written and not ctx.config.background:
        reply += "\n" + NOT_DESCRIBED
    return reply + "\n\n" + trailer(store, session["id"] if session else None)


def _board_links(ctx: ToolContext, args: Mapping[str, Any]) -> list[dict[str, str]]:
    """A new item's links, as the board keeps them: each a kind from board.LINK_KINDS, a title and an address, one
    line each, passed through the credential gate. Raises ToolError, and nothing is added, for any that is not."""
    raw = args.get("links")
    if raw is None:
        return []
    if not isinstance(raw, list) or len(raw) > board.LINKS_MOST:
        raise ToolError(f"links is a list of at most {board.LINKS_MOST}, each {{kind, title, address}}; nothing was "
                        "added")
    links = []
    for n, item in enumerate(raw, 1):
        if not isinstance(item, Mapping):
            raise ToolError(f"link {n} is not {{kind, title, address}}; nothing was added")
        kind = board.link_kind(item.get("kind"))
        if kind not in board.LINK_KINDS:
            raise ToolError(f"link {n}'s kind is one of {', '.join(board.LINK_KINDS)}; nothing was added")
        title = flatten(str(item.get("title") or ""))
        address = flatten(str(item.get("address") or ""))
        if not title or len(title) > board.LINK_TITLE_MAX:
            raise ToolError(f"link {n} needs a title of {board.LINK_TITLE_MAX} characters at most; nothing was added")
        if not address or len(address) > board.LINK_ADDRESS_MAX:
            raise ToolError(f"link {n} needs an address of {board.LINK_ADDRESS_MAX} characters at most; nothing was "
                            "added")
        _refuse_credentials(ctx.config.tokens, (f"link {n}'s title", [item.get("title"), title]),
                            (f"link {n}'s address", [item.get("address"), address]))
        links.append({"kind": kind, "title": title, "address": address})
    return links


def board_write(ctx: ToolContext, args: Mapping[str, Any]) -> str:
    """Add an item to the bulletin board, or change one's status: always with the user's words, quoted (board.py).
    Once an item is made only its status changes."""
    store = ctx.store
    session = _session(ctx, args)
    quote = flatten(_str(args, "quote", max_len=board.QUOTE_MAX) or "")
    if not quote:
        raise ToolError("quote is required: the user's own words that ask for this change, as they wrote them. The "
                        "board changes only when the user asks; nothing was changed")
    item_id = (_str(args, "id", max_len=12) or "").lower() or None
    name = flatten(_str(args, "name", max_len=board.NAME_MAX) or "") or None
    description = flatten(_str(args, "description", max_len=board.DESCRIPTION_MAX) or "") if "description" in args else None
    status_raw = _str(args, "status", max_len=30)
    subject = (_str(args, "subject", max_len=60) or "").lower() or None
    _refuse_credentials(ctx.config.tokens, ("quote", [args.get("quote"), quote]), ("name", [args.get("name"), name]),
                        ("description", [args.get("description"), description]),
                        ("subject", [args.get("subject"), subject]))
    model, model_note = _model(ctx, args)
    fields = _writer_fields(ctx, session, model)
    prompts = store.session_prompts(session["id"]) if session else []
    found = (1 if board.quote_held(quote, prompts) else 0) if prompts else None
    change = {"quote": quote, "quote_found": found, **fields}

    if item_id is None:                                            # a new item
        item_type = (_str(args, "type", max_len=20) or "").lower()
        if item_type not in board.TYPES:
            raise ToolError(f"type is one of {', '.join(board.TYPES)} for a new item; nothing was added")
        if not name:
            raise ToolError("name is required for a new item, 80 characters at most; nothing was added")
        status = board.status_word(status_raw) if status_raw else board.first_status(item_type)
        if status not in board.STATUSES[item_type]:
            raise ToolError(f"a {item_type}'s status is one of {board.allowed(item_type)}; nothing was added")
        links = _board_links(ctx, args)
        item = store.board_add(item_type=item_type, name=name, status=status, description=description or "",
                               subject=subject or (session or {}).get("subject"), change=change, links=links)
        reply = f"added {item['id']} to the board"
    else:
        current = store.board_item(item_id) if board.ITEM_ID.fullmatch(item_id) else None
        if current is None:
            raise ToolError(f"no board item has the id {item_id}; nothing was changed. Ids look like d-1, t-2, p-3, "
                            "b-4")
        fixed = [name for name in ("type", "name", "description", "subject", "links") if args.get(name) is not None]
        if fixed:
            raise ToolError(f"only an item's status changes once it is made, so {', '.join(fixed)} cannot; nothing "
                            "was changed. For anything else, add a new item and close this one")
        if not status_raw:
            raise ToolError("give the status to change it to; nothing was changed")
        status = board.status_word(status_raw)
        if status not in board.STATUSES[current["type"]]:
            raise ToolError(f"a {current['type']}'s status is one of {board.allowed(current['type'])}; "
                            "nothing was changed")
        item, changed = store.board_update(item_id, {"status": status}, change)
        reply = (f"{item_id}: changed {', '.join(changed)}" if changed
                 else f"{item_id}: it already holds those values; nothing was changed")
        if "status" in changed and item.get("closed_at"):
            reply += ". It is closed, so it leaves the board and stays on record"
    reply += "\n" + indent(board.line(item))
    check = {1: "found in this session's own prompts", 0: "not found in this session's own prompts",
             None: "this session keeps no prompts to check it against"}[found]
    reply += f"\nThe user's words, kept with the change: \"{quote}\" ({check})."
    reply += model_note
    if session is None:
        reply += "\nNo session was given; call memory_open and pass its session id so the board knows who changed it."
    return reply + "\n\n" + trailer(store, session["id"] if session else None)


def subject_color(ctx: ToolContext, args: Mapping[str, Any]) -> str:
    """Color a subject on the pages, the journal page, the board and the store viewer (store layout 25): one of the
    eight colors (colors.py), or gray to take it back. Only when the user asks, with their words in quote, checked
    against this session's own prompts where it keeps them, as board_write does. Every change is a new row, kept
    with the user's words and who made it. Colors are for the pages alone: no other tool's reply changes."""
    store = ctx.store
    session = _session(ctx, args)
    quote = flatten(_str(args, "quote", max_len=board.QUOTE_MAX) or "")
    if not quote:
        raise ToolError("quote is required: the user's own words that ask for this color, as they wrote them. A "
                        "subject is colored only when the user asks; nothing was changed")
    subject = (_str(args, "subject", max_len=60) or "").lower()
    color = (_str(args, "color", max_len=30) or "").strip().lower()
    _refuse_credentials(ctx.config.tokens, ("quote", [args.get("quote"), quote]),
                        ("subject", [args.get("subject"), subject]), ("color", [args.get("color"), color]))
    if not subject:
        raise ToolError("subject is required: the subject to color, as the journal page names it; nothing was changed")
    if color not in colors.CHOICES:
        raise ToolError(f"color is one of {colors.said()}; {color or 'nothing'} is not one, so nothing was changed")
    model, model_note = _model(ctx, args)
    fields = _writer_fields(ctx, session, model)
    prompts = store.session_prompts(session["id"]) if session else []
    found = (1 if board.quote_held(quote, prompts) else 0) if prompts else None
    try:
        before, after = store.set_subject_color(subject, color, {"quote": quote, "quote_found": found, **fields})
    except StoreError as exc:
        raise ToolError(f"{exc}; nothing was changed") from exc

    def said(name: str) -> str:
        """A color as the reply names it, with its plain word. Gray for gray, and for a stored name outside the list,
        as the pages show it (colors.css_class): such a name is never said back, and a change kept from it is never
        answered with an error."""
        return f"{name} ({colors.PALETTE[name][0]})" if name in colors.PALETTE else colors.GRAY

    if before == after:
        reply = f"{subject} is {said(after)} already; nothing was changed"
    elif after == colors.GRAY:
        reply = f"{subject} is gray again on the pages, where it was {said(before)}"
    else:
        reply = f"{subject} is {said(after)} on the pages now, where it was {said(before)}"
    if before != after:
        check = {1: "found in this session's own prompts", 0: "not found in this session's own prompts",
                 None: "this session keeps no prompts to check it against"}[found]
        reply += f"\nThe user's words, kept with the change: \"{quote}\" ({check})."
    reply += model_note
    if session is None:
        reply += "\nNo session was given; call memory_open and pass its session id so the change says who made it."
    return reply + "\n\n" + trailer(store, session["id"] if session else None)


def _pin_words_line(event: Mapping[str, Any] | None) -> str:
    """One pin's words and who made it, as the pinned list and the pin log show them."""
    if not event:
        return "  pinned with no event on record"
    who = f"session {short_session(event.get('session'))}" if event.get("session") else "no session"
    who += f" ({event['surface']})" if event.get("surface") else ""
    who += f", model {event['model']}" if event.get("model") else ""
    words = (f"\"{event['quote']}\"" + (f", turn {event['turn']}" if event.get("turn") is not None else "")
             if event.get("quote") else "no words on record")
    return f"  pinned {str(event.get('at') or '')[:16].replace('T', ' ')}Z on {words} · {who}"


def _pin_block(pin: Mapping[str, Any], now: datetime) -> str:
    """One pinned entry, whole, with the pin on its record under it."""
    block = record_block(pin, now=now) if pin["table"] == "record" else journal_block(pin, now=now)
    event = pin.get("pin") or {}
    lines = [block, _pin_words_line(pin.get("pin"))]
    if event.get("project"):
        lines.append(f"  pinned for project {event['project']}")
    if pin.get("superseded_by"):
        lines.append(f"  replaced by {pin['superseded_by']}: no opening shows it, and it stays pinned until it is "
                     "unpinned")
    return "\n".join(lines)


def _pin_history(ctx: ToolContext, args: Mapping[str, Any], session: Mapping[str, Any] | None) -> str:
    """memory_pin with history: the pin log, read only. Every pin, unpin, moved pin and refused try, newest first,
    each with its words, session, surface, model and time; narrowed by id, kind, session, surface, model, since."""
    store = ctx.store
    kind = (_str(args, "kind", max_len=10) or "").lower() or None
    if kind and kind not in store.PIN_LOG_KINDS:
        raise ToolError(f"kind must be one of {', '.join(store.PIN_LOG_KINDS)}, got {kind!r}")
    limit, offset = _int(args, "limit", 30, high=100), _int(args, "offset", 0, low=0, high=100_000)
    rows, total = store.pin_log(
        kind=kind, entry=(_str(args, "id", max_len=20) or "").lower() or None,
        session=_str(args, "session_filter", max_len=80), surface=(_str(args, "surface", max_len=20) or "").lower() or None,
        model=_str(args, "model_filter", max_len=200), since=_since(args), limit=limit, offset=offset)
    head = (f"Pin log, newest first: {total} in all" + (f", {offset + 1} to {offset + len(rows)} here" if rows else "")
            + ". Every pin, unpin, moved pin and refused try.")
    lines = [head]
    for row in rows:
        who = f"session {short_session(row.get('session'))}" if row.get("session") else "no session"
        who += f" ({row['surface']})" if row.get("surface") else ""
        who += f", model {row['model']}" if row.get("model") else ""
        when = str(row.get("at") or "")[:16].replace("T", " ") + "Z"
        if row["refused"]:
            caller = f", called from {SEATS.get(row['caller'], row['caller'])}" if row.get("caller") else ""
            lines.append(f"{when}  REFUSED {row['action']} of {row.get('entry') or refused_entry(row)} by "
                         f"{row['tool']} · {who}{caller}\n  words: \"{row['quote']}\"\n  why: {row['reason']}")
            continue
        what = {"moved": "PIN MOVED " + ("to" if row["action"] == "pin" else "from")}.get(row["kind"], row["kind"].upper())
        target = (f"{row['entry']}" + (f" (the pin came from {row['moved']})" if row["action"] == "pin" else
                                        f" (the pin went to {row['moved']})") if row["kind"] == "moved" else row["entry"])
        words = (f"\"{row['quote']}\"" + (f", turn {row['turn']}" if row.get("turn") is not None else "")
                 + (f", in \"{row['sentence']}\"" if row.get("sentence") and row["sentence"] != row["quote"] else "")
                 if row.get("quote") else "none on record")
        project = f" · for project {row['project']}" if row.get("project") else ""
        lines.append(f"{when}  {what} {target}{project} · {who}\n  words: {words}")
    if offset + len(rows) < total:
        lines.append(f"({total - offset - len(rows)} more: history with offset {offset + len(rows)})")
    return "\n\n".join(lines) + "\n\n" + trailer(store, session["id"] if session else None)


# What a refused pin tells the seat to do next. The server refuses when in doubt, and the user settles it.
# Why a repeat written with pinned true pins nothing: memory_pin pins a record that is in the store already.
REPEAT_PINS_NOTHING = "a repeat pins nothing: memory_pin pins the record, on the user's own words"
PIN_ASK = ("When in doubt the server refuses. Ask the user, and pin or unpin only on their plain command in their "
           "newest prompt: the command is everything they typed in that message, one sentence that begins with pin, "
           "or unpin, and says nothing else, such as \"Pin it.\" or \"Unpin r_0123456789.\" A pinned record is "
           "replaced on \"Replace it and pin it.\"")


def _surface_name(word: str | None) -> str:
    return SEATS.get(str(word or ""), str(word or "unknown"))


def _unplaced(connection: Connection | None) -> str:
    """Why the server cannot place a call, as a refused pin says it: the call came with no connection id, or with one
    the server does not know, or its client's name places it nowhere. Never the name itself: a refusal is shown to every
    session, and a client's name is the client's own words."""
    if connection is not None and connection.transport is None:
        return ("it came with a connection id the server does not know" if connection.id_sent
                else "it came with no connection id")
    return "its client gave no name the server knows"


def _pin_words(ctx: ToolContext, session: Mapping[str, Any] | None, quote: str, *, unpin: bool = False,
               entry_id: str | None = None, replaces: str | None = None, replacing: bool = False
               ) -> tuple[PinWords | None, str | None]:
    """The user's words a pin or an unpin is allowed on, or why it is refused: the pin rule, in the order it
    is checked.

    1. The call gives a quote and names its session.
    2. The session keeps prompts. One that keeps none, a chat seat, one with none of Chronicle's hooks (such as a
       Codex session on the plugin alone) or one with the conversation copies off, can only suggest a pin to the
       user.
    3. The caller's surface, which the server knows from the name its client gave, is the named session's: a seat
       cannot pin on another surface's session. A caller the server cannot place is refused, and the refusal
       says why (_unplaced).
    4. The quote is the user's command in the session's newest prompt (pinrule.check): whole words from the one
       sentence that is everything they typed in it, and that is, whole, one of the command forms. With any other
       sentence around it, it is refused. To pin and to replace a pinned record are two instructions: with *replacing*,
       a new record is to take a pinned record's place, and the sentence must be one of the replace forms. A plain pin
       is not.
    5. One instruction covers one entry. A sentence that names ids covers exactly those: *entry_id*, the entry a
       pin or unpin is for, must be one of them; and a sentence that names ids pins what it names as it is, so a
       new record is pinned on it only when it says to replace one of them (*replaces*). A sentence that names
       none covers one entry, which the store holds it to (PinTaken).

    The words come back bound to the prompt they were read in (PinWords.held), and the store holds them again
    inside its write, against the prompt that is newest then: the user may have written in between (PinStale)."""
    store = ctx.store
    action, what = ("unpin", "an unpin") if unpin else ("pin", "a pin")
    if replacing and not unpin:
        action = "replace"
    if not quote:
        return None, f"{what} needs quote, the user's own words that ask for it, as they wrote them"
    if session is None:
        return None, f"{what} needs the session that asks for it; call memory_open and pass its session id"
    newest = store.newest_prompt(session["id"])
    if newest is None:
        return None, ("this session keeps no prompts to find the user's words in (a chat seat, a session with none "
                      "of Chronicle's hooks, or one with the conversation copies off), so it cannot pin or unpin: "
                      "suggest the pin to the user instead")
    caller, held = ctx.surface_hint, session.get("surface") or "unknown"
    if not caller:
        return None, (f"the server cannot tell which surface this call comes from, since {_unplaced(ctx.connection)}, "
                      f"so it cannot hold the call against the {_surface_name(held)} session it names")
    if caller != held:
        return None, (f"this call comes from {_surface_name(caller)}, by its client's name, and the session it names "
                      f"is a {_surface_name(held)} session: {what} is made only from the session whose own prompt "
                      "asks for it")
    turn, prompt = newest
    if not prompt:
        return None, (f"the server keeps no words for turn {turn}, this session's newest: it is marked not to keep, "
                      "or its prompt never arrived")
    verdict = pinrule.check(action, quote, prompt)
    if not verdict.ok:
        # The newest prompt does not hold the words, so a prompt of this session that does is an older one.
        if verdict.why == pinrule.NOT_IN_PROMPT and pinrule.in_any_prompt(quote, store.session_prompts(session["id"])):
            return None, ("the quoted words are in an older prompt of this session, not its newest: an instruction "
                          "counts in the turn it is given")
        return None, verdict.why
    if verdict.named:
        named = ", ".join(verdict.named)
        if entry_id is not None and entry_id not in verdict.named:
            return None, (f"the user's sentence names {named}, and covers exactly what it names: {entry_id} is not "
                          "among them")
        if entry_id is None and action != "replace":
            return None, (f"the user's sentence names {named}: it pins what it names, as it is (memory_pin). A new "
                          "record is pinned on a command that names no id, such as \"Pin this: ...\", and takes a "
                          "pinned record's place only on words that say to replace it")
        if entry_id is None and replaces not in verdict.named:
            return None, (f"the user's sentence names {named}, and covers exactly what it names: a new record "
                          "replaces a pinned one on it only when that one is among them")
    return PinWords(quote=quote, turn=turn, sentence=verdict.sentence, single=not verdict.named,
                    replace=action == "replace", held=words_held(prompt)), None


def memory_pin(ctx: ToolContext, args: Mapping[str, Any]) -> str:
    """Pin or unpin a record or a journal entry (store layout 22): only on the user's plain instruction in this
    session's newest prompt (_pin_words), one entry an instruction, every pin and unpin on record with the quote,
    the turn and the sentence it came from, the session and the model."""
    store = ctx.store
    session = _session(ctx, args)
    if _bool(args, "history", False):
        return _pin_history(ctx, args, session)
    entry_id = (_str(args, "id", required=True, max_len=20) or "").lower()
    quote = flatten(_str(args, "quote", max_len=board.QUOTE_MAX) or "")
    unpin = _bool(args, "unpin", False)
    project = (_str(args, "project", max_len=60) or "").lower() or None
    # Every field a refusal keeps passes the gate, the id among them: a refused try is shown to every session.
    _refuse_credentials(ctx.config.tokens, ("id", [args.get("id"), entry_id]), ("quote", [args.get("quote"), quote]),
                        ("project", [args.get("project"), project]))
    done = "unpinned" if unpin else "pinned"
    model, model_note = _model(ctx, args)
    fields = _writer_fields(ctx, session, model)
    well_formed = ENTRY_ID.fullmatch(entry_id) is not None

    def refused(reason: str) -> None:
        """Every refused try is kept, so the user can see what a seat asked for and why it was not done. What was
        given for the id is kept only when it is one."""
        store.log_pin_refusal(action="unpin" if unpin else "pin", tool="memory_pin", quote=quote, reason=reason,
                              fields=fields, entry=entry_id if well_formed else None, caller=ctx.surface_hint)

    if not well_formed:                                 # held to its shape before anything else reads or keeps it
        refused("the id given is not a record or journal entry id")
        raise ToolError("id must be a record id or a journal entry id, r_ or j_ and ten characters, such as "
                        f"r_0123456789; nothing was {done}")
    words, refusal = _pin_words(ctx, session, quote, unpin=unpin, entry_id=entry_id)
    if words is None:
        refused(str(refusal))
        raise ToolError(f"{refusal}; nothing was {done}. {PIN_ASK}")
    try:
        was, outcome = store.pin(entry_id, pinned=not unpin, project=project, words=words, fields=fields)
    except PinTaken as exc:
        refused(f"the user's words already {done} {exc.entry}, and one instruction covers one entry")
        raise ToolError(f"the user's words already {done} {exc.entry}, and one instruction covers one entry: a "
                        f"second entry needs its own, or one sentence that names each id; nothing was {done}. "
                        f"{PIN_ASK}") from exc
    except PinStale as exc:
        refused(str(exc))
        raise ToolError(f"{exc}; nothing was {done}. Read their newest prompt before you ask again.") from exc
    except StoreError as exc:                       # an id with the shape of one that names nothing in the store
        refused(str(exc))
        raise ToolError(f"{exc}; nothing was {done}") from exc
    if not outcome:
        reply = f"{entry_id} is {'pinned' if was else 'not pinned'} already; nothing was changed"
    elif outcome == "unpinned":
        reply = f"{entry_id} is unpinned: it leaves the pinned list, and stays in the store"
    elif outcome == "worded":
        reply = (f"{entry_id} was pinned with no words on record, from before pins were kept on record; its pin now "
                 "has the user's words")
    else:
        reply = f"{entry_id} is pinned" + (f" for project {project}" if project else "")
    if outcome:
        reply += f"\nThe user's words, from turn {words.turn} of this session, kept with it: \"{words.sentence}\"."
    return reply + model_note + "\n\n" + trailer(store, session["id"] if session else None)


def note_status(ctx: ToolContext, args: Mapping[str, Any]) -> str:
    """Set a journal note's status (store layout 20). Any session may, on record with its session and model, with
    no quote, since a note is the sessions' own message. Seen is the server's: it is stamped when a session the note
    is for is shown it."""
    store = ctx.store
    session = _session(ctx, args)
    entry_id = (_str(args, "id", required=True, max_len=20) or "").lower()
    status = board.status_word(_str(args, "status", required=True, max_len=30))
    if session is None:                        # the change is kept on record with who made it: no one, no change
        given = _str(args, "session", max_len=80)
        raise ToolError((f"no session has the id {given}" if given else "note_status needs the session that sets it")
                        + ": call memory_open and pass its session id; nothing was changed")
    model, model_note = _model(ctx, args)
    fields = _writer_fields(ctx, session, model)
    try:
        before, after = store.set_note_status(entry_id, status, fields)
    except StoreError as exc:
        raise ToolError(f"{exc}; nothing was changed") from exc
    reply = (f"{entry_id}: status {before} to {after}, kept on record with this session and its model"
             if before != after else f"{entry_id} is {after} already; nothing was changed")
    return reply + model_note + "\n\n" + trailer(store, session["id"])


def memory_recent(ctx: ToolContext, args: Mapping[str, Any]) -> str:
    store = ctx.store
    session = _session(ctx, args)
    kinds = _kinds(args, RECORD_KINDS)
    subject = (_str(args, "subject", max_len=60) or "").lower() or None
    since = _since(args)
    limit = _int(args, "limit", 20, high=100)
    now = utcnow()
    budget = Budget(RECENT_BUDGET)
    if _bool(args, "pinned", False):
        # Every pin, records and journal entries, a page at a time: nothing is left out for want of room.
        offset = _int(args, "offset", 0, low=0, high=100_000)
        pins = [pin for pin in store.pins_now()
                if (not kinds or pin["kind"] in kinds) and (not subject or pin.get("subject") == subject)
                and (not since or str(pin.get("created_at") or "") >= since)]
        page = pins[offset:offset + limit]
        head = f"Pinned now: {len(pins)} in all" + (f", {offset + 1} to {offset + len(page)} here" if page else "")
        blocks = [_pin_block(pin, now) for pin in page]
        text = "\n\n".join([head, *blocks]) if blocks else head + ("" if pins else ". Nothing is pinned"
                                                                 + (" that matches." if kinds or subject or since else "."))
        if offset + len(page) < len(pins):
            text += f"\n\n({len(pins) - offset - len(page)} more: memory_recent with pinned and offset {offset + len(page)})"
        return text + "\n\n" + trailer(store, session["id"] if session else None)

    pinned = store.records_recent(limit=200, kinds=list(kinds) or None, subject=subject, since=since, pinned_only=True)
    budget.section("Pinned", [record_block(r, now=now) for r in pinned])
    recent = store.records_recent(limit=limit, kinds=list(kinds) or None, subject=subject, since=since,
                                  exclude_ids=[r["id"] for r in pinned], auto_last=True)
    budget.section("Newest first, records the server ingested (tagged auto) after the rest",
                   [record_block(r, now=now) for r in recent],
                   empty="no records match." if (kinds or subject or since) else "no records yet.",
                   more_hint="raise limit or narrow with kinds, subject, since")
    return budget.render() + "\n\n" + trailer(store, session["id"] if session else None)


def memory_search(ctx: ToolContext, args: Mapping[str, Any]) -> str:
    store = ctx.store
    session = _session(ctx, args)
    query = _str(args, "query", required=True, max_len=500) or ""
    kinds = _kinds(args, RECORD_KINDS + JOURNAL_KINDS)
    source = (_str(args, "source", max_len=10) or "").lower() or None
    if source and source not in SOURCES:
        raise ToolError(f"source must be stated, verified or inferred, got {source!r}")
    wanted_categories = tuple(_list(args, "categories", max_items=len(categories.NAMES)))
    unknown = categories.unknown(wanted_categories)
    if unknown:
        raise ToolError(f"unknown categories {', '.join(unknown)}; the {categories.VERSION} categories are "
                        + ", ".join(categories.NAMES))
    filters = Filters(
        kinds=kinds,
        subject=(_str(args, "subject", max_len=60) or "").lower() or None,
        tags=tuple(_list(args, "tags")),
        source=source,
        since=_since(args),
        include_journal=_bool(args, "include_journal", True),
        include_turns=_bool(args, "include_turns", False),
        categories=wanted_categories,
        include_dormant=_bool(args, "include_dormant", False),
        pinned=_bool(args, "pinned", False),
    )
    explain = _bool(args, "explain", False)
    limit = _int(args, "limit", 10, high=50)
    now = utcnow()

    if _ID.match(query):
        # An id is a lookup, not a search: the whole record or entry comes back.
        rec = store.get_record(query) if query.startswith("r_") else None
        entry = store.get_journal(query) if query.startswith("j_") else None
        if rec is not None:
            store.note_lookup(query)            # asking for a record by its id is a use of it
            text = record_block(rec, now=now, full=True)
        elif entry is not None:
            if entry.get("kind") == "note":
                entry["note_status"] = store.note_status_now(entry["id"])     # the status it had before this reply
            text = journal_block(entry, now=now)
            if entry.get("kind") == "note" and addressed_to(entry.get("for_"), session):
                store.stamp_seen([entry["id"]], session)      # given whole, as any read that gives it whole stamps it
        else:
            text = f"nothing in the store has the id {query}"
        return text + "\n\n" + trailer(store, session["id"] if session else None)

    turn_id = _TURN_ID.match(query)
    if turn_id:
        # A turn's id returns that turn whole, live or archived; one that names no turn is searched as words.
        n = int(turn_id.group("n"))
        found = store.turns_between(turn_id.group("session"), n, n)
        if found:
            return turn_block(found[0], now=now, full=True) + "\n\n" + trailer(store, session["id"] if session else None)

    hits = ctx.engine.search(query, filters, limit, explain=explain)
    budget = Budget(SEARCH_BUDGET)

    if not hits:
        subjects, tags = ctx.engine.nearest(query)
        lines = [f"No hits for {query!r}" + (" with those filters" if any(
            [filters.kinds, filters.subject, filters.tags, filters.source, filters.since, filters.categories]
        ) else "") + "."]
        if subjects:
            lines.append("Nearest subjects: " + ", ".join(f"{s} ({n})" for s, n in subjects))
        if tags:
            lines.append("Nearest tags: " + ", ".join(f"{t} ({n})" for t, n in tags))
        lines.append("A miss means the store has nothing under these words, not that the thing is unknown; "
                     "try the nearest subject, or different words.")
        return "\n".join(lines) + "\n\n" + trailer(store, session["id"] if session else None)

    budget.add(f"{len(hits)} hit{'s' if len(hits) != 1 else ''} for {query!r}", force=True)
    blocks: list[str] = []
    for i, hit in enumerate(hits):
        if hit.table == "record":
            block = record_block(hit.row, now=now, span=hit.span, passage=hit.passage)
            if filters.include_dormant and is_dormant("record", hit.row, now):
                block += "\n" + indent("dormant: left out of search since it went unused; asking for it by its id "
                                       "wakes it")
            if i < 5:
                # Neighbors are context, and context obeys the same filters as the hit:
                # a source filter never shows a record of another source, not even nearby.
                for nb in store.record_neighbors(hit.row):
                    if _passes(nb, filters):
                        block += "\n" + indent(f"near {nb['id']}: "
                                                + shortened(str(nb["text"]), NEIGHBOR_CHARS, nb["id"], "record"))
        elif hit.table == "journal":
            block = journal_block(hit.row, now=now, span=hit.span, passage=hit.passage)
        else:
            block = turn_block(hit.row, now=now)
        if hit.table != "turn" and hit.row.get("categories"):
            block += "\n" + indent("categories: " + ", ".join(hit.row["categories"]))
        if hit.table != "turn":
            links = links_line(store, hit.id)
            if links:
                block += "\n" + indent(links)
        if explain and hit.why:
            block += "\n" + indent("why: " + hit.why)
        blocks.append(block)
    budget.section("", blocks, more_hint="raise limit")
    return budget.render() + "\n\n" + trailer(store, session["id"] if session else None)


def link_effect(kind: str, from_id: str, to_id: str) -> str:
    """What a live link does to search, in the reply that makes or finds it: the ranker's link order reads updates
    and challenges (engine/ranker.py), and no other kind."""
    if kind == "updates":
        return f"In search, {to_id} now sits right below {from_id}."
    if kind == "challenges":
        return f"In search, {from_id} and {to_id} now sit together."
    return "A link of this kind changes nothing about how search ranks."


def memory_record(ctx: ToolContext, args: Mapping[str, Any]) -> str:
    store = ctx.store
    session = _session(ctx, args)
    kind = (_str(args, "kind", required=True) or "").lower()
    if kind not in RECORD_KINDS:
        raise ToolError(f"kind must be one of {', '.join(RECORD_KINDS)}, got {kind!r}")
    source_raw = _str(args, "source")
    if source_raw is None:
        raise ToolError("source is required and has no default: stated (the user said it), "
                        "verified (checked against an artifact; name it in refs), inferred (your conclusion)")
    source = source_raw.lower()
    if source not in SOURCES:
        raise ToolError(f"source must be stated, verified or inferred, got {source_raw!r}")
    text = flatten(_str(args, "text", required=True) or "")
    if not text:
        raise ToolError("text is empty")
    cap = ctx.config.record_cap
    if len(text) > cap:
        raise ToolError(f"rejected: the record is {len(text):,} characters, the cap is {cap:,} "
                        f"({len(text) - cap:,} over); nothing was written. One record is one line; "
                        "split it, or write a journal entry for anything longer.")
    if kind == "anchor" and not ANCHOR_SHAPE.match(text):
        raise ToolError("an anchor is one line in the shape CLAIM: ... => OUTCOME: ...; nothing was written")
    _refuse_credentials(ctx.config.tokens, ("text", text))
    refs = _list(args, "refs", lower=False, max_items=12, max_len=300)
    if source == "verified" and not refs and ctx.config.require_refs_on_verified:
        raise ToolError("a verified record needs refs naming what was checked (a path, a command, a URL); "
                        "nothing was written")
    # With no subject given, the record takes its session's, as a journal entry does.
    subject = (_str(args, "subject", max_len=60) or "").lower() or (session or {}).get("subject") or None
    tags = _list(args, "tags")
    _refuse_posted(tags)
    _refuse_credentials(ctx.config.tokens, ("refs", [args.get("refs"), refs]), ("tags", [args.get("tags"), tags]),
                        ("subject", [args.get("subject"), subject]))
    written = _metadata(ctx, args)
    pinned = _bool(args, "pinned", False)
    pin_quote = flatten(_str(args, "quote", max_len=board.QUOTE_MAX) or "") if pinned else ""
    if pin_quote:
        _refuse_credentials(ctx.config.tokens, ("quote", [args.get("quote"), pin_quote]))
    supersedes = _str(args, "supersedes", max_len=20)
    if supersedes and store.get_record(supersedes) is None:
        raise ToolError(f"supersedes names {supersedes}, which is not in the store; nothing was written")
    # A pin as the record is written follows the pin rule (_pin_words). So does replacing a pinned record, and that
    # is its own instruction: it is replaced only on words that say to replace it, and then its pin moves here.
    replacing = bool(pinned and supersedes and store.is_pinned(supersedes))
    pin_words, pin_refused = (_pin_words(ctx, session, pin_quote, replaces=supersedes, replacing=replacing)
                              if pinned else (None, None))

    model, model_note = _model(ctx, args)
    fields = _writer_fields(ctx, session, model)
    # Each text once per project. A write that names the record it supersedes is a correction, and a correction
    # says something else than every record that only reads like it: the one it names, and any third one. So only
    # the very same text is a repeat then (the link set after the fact, below). Anything else is written, with the
    # link, and counted on no record.
    #
    # What the store holds is looked at, and the record or the sighting written, in one transaction (store.writing):
    # another seat writing the same text at the same moment comes before this write or after it, never between its
    # look and its write. So neither write fails, and neither misses the sighting or the link the other calls for.
    count, record_id, across = 0, "", None
    old_pinned = kept_pinned = False
    try:
        with store.writing() as now:
            # The words were read before this write waited its turn: they are held again here, against the prompt
            # that is newest now, and against what the record it replaces is now.
            if pin_words is not None and not now.words_current(fields["session"], pin_words):
                pin_words, pin_refused = None, str(PinStale())
            if pin_words is not None:
                taken = now.pin_taken(fields["session"], pin_words)
                if taken:
                    pin_words, pin_refused = None, (f"the user's words already pinned {taken}, and one instruction "
                                                    "covers one entry")
            old_pinned = bool(supersedes and (now.get_record(supersedes) or {}).get("pinned"))
            if old_pinned and pin_words is not None and not pin_words.replace:
                pin_words, pin_refused = None, (f"{supersedes} is pinned, and the user's words say to pin, not to "
                                                "replace it")
            kept_pinned = old_pinned and pin_words is None      # no words to replace it on: it stays as it is
            duplicate, elsewhere = find_repeat(now, text, subject, fuzzy=not supersedes)
            if duplicate is not None and duplicate.record_id == supersedes:
                pass                                            # the same text naming itself: nothing to write
            elif duplicate is not None:
                count = now.bump_sighting(duplicate.record_id, how=duplicate.how, similarity=duplicate.similarity,
                                          session=fields["session"], surface=fields["surface"], seat=fields["seat"],
                                          source=source, refs=refs, text=text, model=fields["model"],
                                          model_from=fields["model_from"])
            else:
                across = linkrules.elsewhere(now, elsewhere) if elsewhere is not None else None
                record_id = now.insert_record(
                    kind=kind, text=text, text_norm=normalize(text), source=source, subject=subject, tags=tags,
                    pinned=pin_words is not None, session=fields["session"], surface=fields["surface"],
                    seat=fields["seat"], supersedes=None if kept_pinned else supersedes, refs=refs,
                    enrichment=written, model=fields["model"], model_from=fields["model_from"],
                    enrich=ctx.config.background, links=[across] if across is not None else (),
                    pin_words=pin_words,
                )
    except StoreError as exc:
        raise ToolError(f"nothing was written: {exc}") from exc
    if duplicate is not None and duplicate.record_id == supersedes:
        reply = (f"Nothing was written and nothing was counted: the text is the same as {supersedes}, the record "
                 "it names in supersedes, and a record cannot supersede itself. A correction says something else; "
                 "name the record this one replaces.")
        return reply + model_note + "\n\n" + trailer(store, session["id"] if session else None)
    if duplicate is not None:
        how = "the same text" if duplicate.how == "exact" else f"nearly the same text ({duplicate.similarity:.0%} overlap)"
        reply = (f"already in the store as {duplicate.record_id} ({how}); its sighting count is now {count}. "
                 "Nothing new was written.")
        moved, not_set = False, None
        if supersedes:
            # The link set after the fact: the same text again, with supersedes, sets the link on this session's
            # own earlier record when it has none. Nothing else changes.
            existing = store.get_record(duplicate.record_id) or {}
            if existing.get("supersedes"):
                reply += f" It already supersedes {existing['supersedes']}; the link is set once and stays."
                not_set = (f"the link was not set: {duplicate.record_id} already supersedes "
                           f"{existing['supersedes']}, and the link is set once")
            elif existing.get("session") != fields["session"]:
                reply += (f" The link was not set: {duplicate.record_id} was written by session "
                          f"{short_session(existing.get('session'))}, not this one, and another session's record is "
                          "left as it is.")
                not_set = (f"the link was not set: {duplicate.record_id} was written by another session, and another "
                           "session's record is left as it is")
            else:
                try:
                    linked = store.set_supersedes(duplicate.record_id, supersedes, session=fields["session"],
                                                  pin_words=pin_words, fields=fields)
                except PinTaken as exc:
                    linked, pin_refused = "", (f"the user's words already pinned {exc.entry}, and one instruction "
                                               "covers one entry")
                except PinStale as exc:
                    linked, pin_refused = "", str(exc)
                if linked == "moved":
                    moved = True
                    reply += (f"\n{duplicate.record_id} now supersedes {supersedes}, which was pinned: the link was "
                              f"set on your earlier write and the pin moved to {duplicate.record_id}, on the user's "
                              f"words from turn {pin_words.turn} of this session, kept with it: "
                              f"\"{pin_words.sentence}\".")
                elif linked:
                    reply += (f"\n{duplicate.record_id} now supersedes {supersedes}: the link was set on your "
                              f"earlier write, and {supersedes} leaves memory_recent and the opener, kept for history.")
                elif (store.get_record(supersedes) or {}).get("supersedes") == duplicate.record_id:
                    # A loop is told before the pin: no words make a loop a link, so the loop is the reason, in the
                    # reply and in the pin log.
                    reply += f" The link was not set: {supersedes} already supersedes {duplicate.record_id}, a loop."
                    not_set = f"the link was not set: {supersedes} already supersedes {duplicate.record_id}, a loop"
                elif store.is_pinned(supersedes):
                    reply += (f" The link was not set: {supersedes} is pinned, and a pinned record is replaced only "
                              f"on the user's own words{': ' + pin_refused if pin_refused else ''}. It stays in "
                              f"every opening. {PIN_ASK}")
                else:
                    # Every other reason is looked at before the link is set, so the records changed between the
                    # look and the write: another write of this session set the link first.
                    reply += (" The link was not set: the records changed while this write waited; read the record "
                              "back to see how it stands.")
                    not_set = "the link was not set: the records changed while this write waited"
        elif pinned:
            reply += (" A repeat pins nothing: memory_pin pins the record, on the user's own words. To change it, "
                      "write a record that supersedes it or search for it and read it back.")
        if pinned and not moved:
            # A pin asked for and not made is a refused try, kept in the pin log as every other is
            # (docs/pins-details.md), under the record the pin would have moved to. A pinned record's pin moves only
            # with the link; with none to move, a repeat pins nothing. A link that cannot be set at all is the
            # reason, as the reply gives it, even when the words were refused too.
            if supersedes and store.is_pinned(supersedes):
                reason = not_set or pin_refused or "the link was not set"
            else:
                reason = REPEAT_PINS_NOTHING
                if supersedes:                      # the link was the reply's news; the pin was not made either
                    reply += " A repeat pins nothing: memory_pin pins the record, on the user's own words."
            store.log_pin_refusal(action="pin", tool="memory_record", quote=pin_quote, reason=reason, fields=fields,
                                  entry=duplicate.record_id, caller=ctx.surface_hint)
        return reply + model_note + "\n\n" + trailer(store, session["id"] if session else None)

    linked = linkrules.propose_quietly(store, record_id)
    if ctx.config.background:
        linkcheck.queue(store, linked)                  # the model checks each update and challenge the rule made

    parts = [f"stored {record_id}", kind, source]
    if subject:
        parts.append(f"subject {subject}")
    if pin_words is not None:
        parts.append("pinned")
    if fields["model"]:
        parts.append(f"as {fields['model']}")
    if written:
        parts.append(_described(written))
    reply = " · ".join(parts)
    if pin_refused:
        store.log_pin_refusal(action="pin", tool="memory_record", quote=pin_quote, reason=pin_refused, fields=fields,
                              entry=record_id, caller=ctx.surface_hint)
        reply += f"\nWritten, not pinned: {pin_refused}. {PIN_ASK}"
    if kept_pinned:
        reply += (f"\n{supersedes} was not superseded: it is pinned, and a pinned record is replaced only on the "
                  f"user's own words. {record_id} is an ordinary record, and {supersedes} stays in every opening. "
                  "When the user says to replace it (\"Replace it and pin it.\"), write this text again with "
                  f"supersedes {supersedes}, pinned true and their words in quote: the link is set and the pin "
                  "moves.")
    elif supersedes:
        reply += f"\n{supersedes} is now superseded by {record_id}"
        if old_pinned:
            reply += (f"; it was pinned, and its pin moved to {record_id} on the user's words from turn "
                      f"{pin_words.turn} of this session, kept with both: \"{pin_words.sentence}\"")
    if across is not None:
        reply += (f"\nlinked as related, for browsing: {across['basis']}. This record is project {subject}'s own, so "
                  "a search there finds it.")
    for link in linked:
        if link["kind"] != "related":
            reply += (f"\n{record_id} {link['kind']} {link['to_id']} (proposed by rule, inferred: {link['basis']}). "
                      + link_effect(link["kind"], record_id, link["to_id"]))
            if ctx.config.background and linkcheck.needs_check(link):
                reply += " The background work's model will check it."
    if not supersedes:
        # The closest existing record, when one is close: below the duplicate bar, at or above the report's floor,
        # and not one the rule named above. The write stands; a session that meant an update can set the link
        # with the same text and supersedes.
        named = [link["to_id"] for link in linked if link["kind"] != "related"]
        near = nearest_below_bar(store, text, exclude=(record_id, *named))
        if near is not None:
            record = store.get_record(near.record_id) or {}
            reply += (f"\nnearest existing record: {near.record_id} ({near.similarity:.0%} of their words shared, "
                      f"{str(record.get('created_at') or '')[:10]}): "
                      f"{shortened(str(record.get('text') or ''), BRIEF_RECORD_CHARS, near.record_id, 'record')}"
                      f"\nIf this record replaces it, write this record again with supersedes {near.record_id}: the "
                      "repeat is counted, not stored twice, and the link is set.")
    related = [link["to_id"] for link in linked if link["kind"] == "related"]
    if related:
        reply += f"\nrelated, for browsing: {', '.join(related)} (proposed by rule, inferred)"
    if source == "verified" and not refs:
        count = store.meta_increment("verified_without_refs")
        reply += (f"\nverified with no refs ({count} so far). Name what you checked in refs when you can; "
                  "a high count turns refs on as a requirement.")
    if session is None:
        reply += "\nNo session was given; call memory_open and pass its session id on every call."
    reply += model_note
    if not written and not ctx.config.background:
        reply += "\n" + NOT_DESCRIBED
    return reply + "\n\n" + trailer(store, session["id"] if session else None)


def links_line(store: Store, entry_id: str) -> str | None:
    """The live links of an entry, as a search hit lists them: the newest LINKS_SHOWN, each read from this entry's
    side, with who proposed it and how sure. None when it has none. This only shows them: a live update or challenge
    sets where the two sit in search (the ranker's link order, engine/ranker.py), and no other kind of link changes
    how search ranks."""
    live = [link for link in store.links_for(entry_id) if not link.get("reversed_at") and link["kind"] != "related"]
    if not live:
        return None
    parts = [f"{LINK_WORDS[link['kind']][0 if link['direction'] == 'from' else 1]} {link['other']} "
             f"({link['proposed_by']}, {link['source']}{', confirmed' if link.get('confirmed_at') else ''})"
             for link in live[:LINKS_SHOWN]]
    more = len(live) - LINKS_SHOWN
    return "links: " + "; ".join(parts) + (f"; {more} more on its page" if more > 0 else "")


def memory_link(ctx: ToolContext, args: Mapping[str, Any]) -> str:
    """Say that one entry supports or challenges another, or undo a link, any link, the rule's among them."""
    store = ctx.store
    session = _session(ctx, args)
    model, model_note = _model(ctx, args)
    fields = _writer_fields(ctx, session, model)
    basis = flatten(_str(args, "basis", max_len=LINK_BASIS_MAX) or "")
    _refuse_credentials(ctx.config.tokens, ("basis", [args.get("basis"), basis]))
    undo = _str(args, "undo", max_len=20)
    trail = model_note + "\n\n" + trailer(store, session["id"] if session else None)
    if undo:
        if any(_str(args, key) for key in ("kind", "from", "to", "source")):
            raise ToolError("undo takes a link's id alone, and basis for why; nothing was changed")
        if store.get_link(undo) is None:
            raise ToolError(f"undo names {undo}, which is not a link in the store; nothing was changed")
        try:
            link = store.reverse_link(undo, by="writer", session=fields["session"], basis=basis,
                                      model=fields["model"])
        except StoreError as exc:
            raise ToolError(f"nothing was changed: {exc}") from exc
        return (f"undone {undo}: {link['from_id']} {link['kind']} {link['to_id']}, proposed by {link['proposed_by']}. "
                "It stays on record, and the rule never proposes it again." + trail)

    kind = (_str(args, "kind", required=True) or "").lower()
    if kind not in LINK_TOOL_KINDS:
        raise ToolError(f"kind must be supports or challenges, got {kind!r}; nothing was linked. The rule proposes "
                        "updates by itself, and supersedes on memory_record replaces a record.")
    source_raw = _str(args, "source")
    if source_raw is None:
        raise ToolError("source is required and has no default: stated (the user said it), verified (checked "
                        "against an artifact), inferred (your conclusion)")
    source = source_raw.lower()
    if source not in SOURCES:
        raise ToolError(f"source must be stated, verified or inferred, got {source_raw!r}")
    from_id = _str(args, "from", required=True, max_len=20) or ""
    to_id = _str(args, "to", required=True, max_len=20) or ""
    for entry_id in (from_id, to_id):
        record = store.get_record(entry_id)
        if record is not None and record.get("system"):
            raise ToolError(f"{entry_id} is a page snapshot, which is never linked; nothing was linked")
    try:
        link, what = store.add_link(kind=kind, from_id=from_id, to_id=to_id, proposed_by="writer", source=source,
                                    basis=basis, session=fields["session"], surface=fields["surface"],
                                    model=fields["model"], model_from=fields["model_from"])
    except StoreError as exc:
        raise ToolError(f"nothing was linked: {exc}") from exc
    if what == "exists":
        reply = (f"already linked as {link['id']}: {from_id} {kind} {to_id}, proposed by {link['proposed_by']}. "
                 "Nothing new was written.")
    else:
        reply = f"linked {link['id']}: {from_id} {kind} {to_id} · {source}"
    reply += "\n" + link_effect(kind, from_id, to_id) + " Search and both entries' pages show it."
    if session is None:
        reply += "\nNo session was given; call memory_open and pass its session id on every call."
    return reply + trail


# ---------------------------------------------------------------------- registry

_SESSION_ARG = {"type": "string", "description": "Your session id from memory_open. Pass it on every call."}
_MODEL_ARG = {"type": "string", "description": (
    "The model writing this (for example claude-opus-5-5), when you know it. Leave it out to use the one your "
    "session named at memory_open or its client reported.")}

# The tools as a service with the background work on tells them. tool_specs() makes the list a client is given.
_SPECS: list[dict[str, Any]] = [
    {
        "name": "memory_open",
        "description": (
            "Call this first in every conversation. One call returns the latest handoff, notes for you, recent "
            "checkpoints from every session, pinned records, recent records, and your session id. "
            "Pass that session on every later call. Pass your previous session id to resume it. Pass surface and "
            "model, so everything you write carries where it came from and which model wrote it."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "session": {"type": "string", "description": "A previous session id to resume; omit to start a new one."},
                "surface": {"type": "string", "description": (
                    f"Where you are working: {SURFACE_CHOICES}. It labels everything this session writes. When your "
                    "app's own name already says which one you are, that name decides.")},
                "subject": {"type": "string", "description": "The project this conversation is about (for example website or billing-api); the opener then leads with that subject's handoff. A session opened without one has no subject until a later memory_open names it."},
                "ingest": {"type": "boolean", "description": "Claude Code sessions: false stops the server writing records from this session's mirrored turns (checkpoints go on); true turns it back on. On by default."},
                "focus": {"type": "boolean", "description": "Focus mode, for this session only: true keeps its opening, memory_open and journal_read to its own project, with every pin and any note addressed to it; false turns it off. Off until a session turns it on. It needs a project: pass subject with it when the session has none."},
                "model": {"type": "string", "description": (
                    "The model you are (for example claude-opus-5-5), when you know it. Everything this session "
                    "writes carries it, unless a write names another. Where your client reports the model itself "
                    "(Claude Code and Codex do), the client's stands.")},
            },
        },
    },
    {
        "name": "journal_read",
        "description": (
            "Re-read the shared journal any time: the latest handoff, notes for you, and recent checkpoints from "
            "every session. Narrow with since (2026-01-15 or 7d), kinds, session_filter. A note this session wrote is "
            'under neither "Notes for you" nor the checkpoints: read with kinds ["note"] to see it (session_filter '
            "narrows that to one session's), or memory_search its id, which journal_write's reply gives."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "session": _SESSION_ARG,
                "since": {"type": "string", "description": "ISO time or a span: 7d, 12h, 30m."},
                "kinds": {"type": "array", "items": {"type": "string", "enum": list(JOURNAL_KINDS)},
                          "description": "Limit to these entry kinds."},
                "session_filter": {"type": "string", "description": "Only entries written by this session id."},
                "subject": {"type": "string", "description": "Only entries on this subject; the handoff shown is that subject's."},
                "for_me": {"type": "boolean", "description": "Include notes addressed to you (default true)."},
                "limit": {"type": "integer", "description": "Entries to return (default 12, max 50)."},
                "tag": {"type": "string", "description": "Only entries carrying this tag. item:<id> (item:t-3) also "
                                                         "reads that board item's record: every change and who asked. "
                                                         "posted: every entry filed under an item on the board. An = "
                                                         "in front (=posted) asks for the tag exactly as stored."},
            },
        },
    },
    {
        "name": "journal_write",
        "description": (
            "Write to the shared journal. A checkpoint (done, decided, ruled out, open, next; 2,000 characters at most) "
            "when you finish something, before you say it is done, when a decision lands, when a path is ruled out, or "
            "when the topic changes. A handoff (8,000 at most) when the session is ending or the seat is running out: "
            "what you were doing and what comes next. A note (2,000 at most) for anything another session should know. "
            "Give every entry a subject (the project, for example website or billing-api) so the right session finds it, "
            "and address handoffs and notes with for: all, chat, code, a session id or the eight characters a listing "
            "prints for one (a label that names several reaches each), or a project by its whole name, as a word of "
            "its own or as a hyphen-joined part of a longer word, such as \"the Website session\". The reply says who "
            "a note reaches."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "session": _SESSION_ARG,
                "kind": {"type": "string", "enum": list(JOURNAL_KINDS)},
                "text": {"type": "string"},
                "subject": {"type": "string", "description": "The project this entry is about, for example website or billing-api. Defaults to your session's subject, else the first tag."},
                "tags": {"type": "array", "items": {"type": "string"}, "description": (
                    "Other subjects this touches. Reserved, checked by the server: item:<board id> files the entry "
                    "under a board item, with type:<decision, task or project> and status:<one of that type's>.")},
                "for": {"type": "string", "description": "Handoffs and notes: who this is for. all, chat, code, a session id or the eight characters a listing prints for one (a label that names several reaches each), or a project by its whole name, as a word of its own or as a hyphen-joined part of a longer word, such as the Website session."},
                "turns": {"type": "object", "properties": {"from": {"type": "integer"}, "to": {"type": "integer"}},
                          "description": "Checkpoints only: the turn span this covers."},
                "model": _MODEL_ARG,
            },
            "required": ["kind", "text"],
        },
    },
    {
        "name": "memory_recent",
        "description": (
            "Pinned records first, then the newest records, each with its kind, source, subject and date; records the "
            "server ingested from Claude Code turns (tagged auto) come after the ones written on purpose. With "
            "pinned, only what is pinned now, records and journal entries, each whole with the user's words that "
            "pinned it, a page at a time (offset)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "session": _SESSION_ARG,
                "limit": {"type": "integer", "description": "Default 20, max 100."},
                "pinned": {"type": "boolean", "description": "Only what is pinned now, every pin, a page at a time."},
                "offset": {"type": "integer", "description": "With pinned: how many pins to skip (the next page)."},
                "kinds": {"type": "array", "items": {"type": "string", "enum": list(RECORD_KINDS)}},
                "subject": {"type": "string"},
                "since": {"type": "string", "description": "ISO time or a span: 7d, 12h, 30m."},
            },
        },
    },
    {
        "name": "memory_search",
        "description": (
            "Search every record and journal entry by words, kind, source, subject, tag, category or "
            "date. Use it before assuming something is unknown; a miss returns the nearest subjects. Set "
            "include_turns to search raw Claude Code turns as well, include_dormant to find records left unused so "
            "long they sleep out of search, pinned to search only what is pinned now, and explain to see why "
            "each hit ranked where it did."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "session": _SESSION_ARG,
                "query": {"type": "string"},
                "kinds": {"type": "array", "items": {"type": "string", "enum": list(RECORD_KINDS + JOURNAL_KINDS)}},
                "subject": {"type": "string"},
                "tags": {"type": "array", "items": {"type": "string"}},
                "categories": {
                    "type": "array", "items": {"type": "string", "enum": list(categories.NAMES)},
                    "description": f"Any of these category tags ({categories.VERSION}); leaves turns out.",
                },
                "source": {"type": "string", "enum": list(SOURCES)},
                "since": {"type": "string", "description": "ISO time or a span: 7d, 12h, 30m."},
                "limit": {"type": "integer", "description": "Default 10, max 50."},
                "include_journal": {"type": "boolean", "description": "Default true."},
                "include_turns": {"type": "boolean", "description": "Default false."},
                "include_dormant": {"type": "boolean", "description": "Default false."},
                "pinned": {"type": "boolean", "description": "Default false. Only what is pinned now, records and "
                                                              "journal entries."},
                "explain": {"type": "boolean", "description": "Default false. Each hit shows what scored it and every "
                                                               "rule that moved it."},
            },
            "required": ["query"],
        },
    },
    {
        "name": "memory_record",
        "description": (
            "Keep a durable memory, one line. kind: fact, decision, anchor (a claim and its outcome in one line, "
            "CLAIM: ... => OUTCOME: ...), preference, reference, plan (what is to be done, with when and by whom "
            "when known). source is required and has no default: stated "
            "(the user said it), verified (checked against an artifact; name it in refs), inferred (your conclusion). "
            "When the user says remember this, write an ordinary record and ask them whether to pin it. pinned only "
            "when the user says to pin it, with their words in quote: the server pins only on a plain command in "
            "this session's newest prompt, a message that is one sentence, begins with pin and names no id "
            "(\"Pin it.\", \"Pin this: ...\"), and one instruction covers one record. "
            "supersedes names the record this one replaces; a pinned record is replaced only with pinned and words "
            "that say to replace it (\"Replace it and pin it.\"), and its pin then moves to this record. The reply names "
            "the closest existing record when one is close; to make this record replace it, write the same text "
            "again with supersedes set to that record."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "session": _SESSION_ARG,
                "kind": {"type": "string", "enum": list(RECORD_KINDS)},
                "text": {"type": "string"},
                "source": {"type": "string", "enum": list(SOURCES)},
                "subject": {"type": "string", "description": "The project, person or area, for example website or billing-api. Defaults to your session's subject."},
                "tags": {"type": "array", "items": {"type": "string"}},
                "pinned": {"type": "boolean", "description": "Pin it, only on the user's words in quote."},
                "quote": {"type": "string", "description": (
                    "With pinned: the user's own words asking to pin it, as they wrote them, from their newest "
                    "prompt, where the command is everything they typed. Otherwise the record is written "
                    "unpinned.")},
                "supersedes": {"type": "string", "description": "The id of the record this one replaces."},
                "refs": {"type": "array", "items": {"type": "string"}, "description": "What backs a verified record: a path, a command, a URL."},
                "model": _MODEL_ARG,
            },
            "required": ["kind", "text", "source"],
        },
    },
    {
        "name": "memory_link",
        "description": (
            "Say that one entry supports or challenges another, or undo a link. from is the entry that makes the "
            "claim and to is the entry it is about: a record (r_...) or a journal entry (j_...). source is required "
            "and has no default, as for memory_record. basis says why, in one line. undo names a link (l_...) to "
            "take back, any link, one the rule proposed among them; it stays on record. Search shows links under "
            "each hit. A live challenge also sets where the two sit in search; a support changes nothing about how "
            "search ranks."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "session": _SESSION_ARG,
                "kind": {"type": "string", "enum": list(LINK_TOOL_KINDS)},
                "from": {"type": "string", "description": "The entry that makes the claim."},
                "to": {"type": "string", "description": "The entry the claim is about."},
                "source": {"type": "string", "enum": list(SOURCES)},
                "basis": {"type": "string", "description": "Why, in one line."},
                "undo": {"type": "string", "description": "A link's id (l_...) to take back; give basis for why."},
                "model": _MODEL_ARG,
            },
        },
    },
    {
        "name": "board_write",
        "description": (
            "The bulletin board pinned atop the journal and every opening: the user's open decisions, tasks, "
            "projects and posts. Add an item (omit id), with its links if any; or change one's status (give id): once "
            "made, only the status changes. Only when the user asks: quote is their own words that ask for it, and "
            "the server checks them against this session's own prompts where it keeps them. Statuses: decision "
            "open, in progress, settled, superseded; task open, in progress, blocked, done; project active, paused, "
            "done, retired; post open, in progress, on hold, seen, answered, closed. A closed item leaves the board "
            "and stays on record."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "session": _SESSION_ARG,
                "quote": {"type": "string", "description": "The user's own words asking for this change, as they wrote them."},
                "id": {"type": "string", "description": "The item to change, such as t-3 or b-1; omit to add one."},
                "type": {"type": "string", "enum": list(board.TYPES), "description": "A new item's type."},
                "name": {"type": "string", "description": "A new item's title, 80 characters at most."},
                "description": {"type": "string", "description": "A new item's one brief line, 160 characters at most."},
                "status": {"type": "string", "description": "One of the item's type's statuses."},
                "subject": {"type": "string", "description": "The project a new item belongs to; it takes your session's."},
                "links": {"type": "array", "maxItems": board.LINKS_MOST, "description": "A new item's links.", "items": {
                    "type": "object",
                    "properties": {"kind": {"type": "string", "enum": list(board.LINK_KINDS)},
                                   "title": {"type": "string", "description": "80 characters at most."},
                                   "address": {"type": "string", "description": "A URL, a path or an id; 300 at most."}},
                    "required": ["kind", "title", "address"]}},
                "model": _MODEL_ARG,
            },
            "required": ["quote"],
        },
    },
    {
        "name": "subject_color",
        "description": (
            "Color a subject on the pages, the journal page, the board and the store viewer: one of eight colors, or "
            "gray to take it back. Only when the user asks: quote is their own words that ask for it, and the server "
            "checks them against this session's own prompts where it keeps them, as board_write does. The colors, each "
            f"with the plain color a user may say for it: {colors.said()}. A subject nobody has colored is gray. "
            "Every change is kept with the user's words; no other tool's reply changes."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "session": _SESSION_ARG,
                "subject": {"type": "string", "description": "The subject to color, as the journal page names it."},
                "color": {"type": "string", "enum": list(colors.CHOICES),
                          "description": "One of the eight colors, or gray to take the subject back."},
                "quote": {"type": "string", "description": "The user's own words asking for this color, as they wrote them."},
                "model": _MODEL_ARG,
            },
            "required": ["subject", "color", "quote"],
        },
    },
    {
        "name": "memory_pin",
        "description": (
            "Pin a record or a journal entry so every session sees it in its opening, or unpin it. Only on the "
            "user's command in their newest prompt: quote is their own words from a message that is one sentence, "
            "begins with pin (unpin, to unpin), with at most yes, ok, please, let's, sure or go ahead and in front, "
            "and says nothing else, such as \"Pin it.\" or \"Unpin r_0123456789.\" The server refuses every other "
            "sentence, a command with any other sentence around it in that message, and an older prompt; then ask "
            "the user again, and tell them the form. One instruction covers one entry; a sentence that names ids "
            "(r_... or j_...) covers exactly those, one call each. A session that keeps no prompts (a chat seat) can "
            "only suggest a pin to the user. A pin may name a project. Every pin and unpin is kept on record, and "
            "so is every try the server refused: history reads that log."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "session": _SESSION_ARG,
                "id": {"type": "string", "description": "The record (r_...) or journal entry (j_...) to pin. With "
                                                          "history, only that entry's pins."},
                "history": {"type": "boolean", "description": (
                    "Read the pin log and change nothing: every pin, unpin, moved pin and refused try, newest "
                    "first, each with its words, session, surface, model and time. No quote is needed.")},
                "kind": {"type": "string", "enum": ["pin", "unpin", "moved", "refused"],
                         "description": "With history: only these."},
                "session_filter": {"type": "string", "description": "With history: only this session's."},
                "surface": {"type": "string", "description": "With history: only this surface's."},
                "model_filter": {"type": "string", "description": "With history: only this model's."},
                "since": {"type": "string", "description": "With history: ISO time or a span: 7d, 12h, 30m."},
                "limit": {"type": "integer", "description": "With history: default 30, max 100."},
                "offset": {"type": "integer", "description": "With history: how many to skip (the next page)."},
                "quote": {"type": "string", "description": (
                    "The user's own words asking for it, as they wrote them: whole words from their newest "
                    "prompt, which is the command and nothing else, and begins with pin, or unpin to unpin.")},
                "unpin": {"type": "boolean", "description": "True to unpin."},
                "project": {"type": "string", "description": "The project a pin belongs under, if any."},
                "model": _MODEL_ARG,
            },
        },
    },
    {
        "name": "note_status",
        "description": (
            "Set a journal note's status: open, in progress, on hold, answered or closed. Any session may; every "
            "change is kept on record with the session and model. Seen is not set here: the server stamps it when a "
            "session the note is for is shown it."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "session": _SESSION_ARG,
                "id": {"type": "string", "description": "The note's id, j_..."},
                "status": {"type": "string", "enum": ["open", "in progress", "on hold", "answered", "closed"]},
                "model": _MODEL_ARG,
            },
            "required": ["id", "status"],
        },
    },
]

# The search metadata a session writes for its own entry, as journal_write and memory_record take it.
_METADATA_PROPERTIES: dict[str, dict[str, Any]] = {
    "gist": {"type": "string", "description": (
        "One sentence that says what this entry says, on purpose in other words than the entry uses.")},
    "keywords": {"type": "array", "items": {"type": "string"}, "description": (
        "8 to 15 words or short phrases someone might type when looking for this entry, including everyday "
        "wording for its technical terms.")},
    "search_queries": {"type": "array", "items": {"type": "string"}, "description": (
        "Up to 3 questions this entry answers and few other entries would, with its exact names in them: files, "
        "functions, versions, people, decisions.")},
}
_DESCRIBE = {
    "journal_write": (" Describe every entry as you write it, so a later search in other words still finds it: "
                      "pass gist, keywords and search_queries."),
    "memory_record": (" Describe it as you write it, so a later search in other words still finds it: pass gist, "
                      "keywords and search_queries."),
}


def tool_specs(background: bool = False, copies: bool = True) -> list[dict[str, Any]]:
    """The tools as a client is told them.

    With the background work off (the default) nothing on the server describes an entry, so journal_write and
    memory_record take the search metadata from the session that writes it, and ask for it; and memory_open
    does not offer the ingest switch, since the server writes nothing from mirrored turns. With the background
    work on, the worker writes the metadata and the tools are told as they always were. With the background work
    on and the conversation copies off (*copies*), the ingest switch is left out as well: there are no turns to
    write from. The handlers take the same arguments either way."""
    specs = copy.deepcopy(_SPECS)
    for spec in specs:
        properties = spec["inputSchema"]["properties"]
        if spec["name"] == "memory_open" and not (background and copies):
            del properties["ingest"]
        if background:
            continue
        if spec["name"] in _DESCRIBE:
            spec["description"] += _DESCRIBE[spec["name"]]
            properties.update(copy.deepcopy(_METADATA_PROPERTIES))
    return specs


TOOL_SPECS = tool_specs()       # as a service on its defaults tells them

HANDLERS: dict[str, Callable[[ToolContext, Mapping[str, Any]], str]] = {
    "memory_open": memory_open,
    "journal_read": journal_read,
    "journal_write": journal_write,
    "memory_recent": memory_recent,
    "memory_search": memory_search,
    "memory_record": memory_record,
    "memory_link": memory_link,
    "board_write": board_write,
    "subject_color": subject_color,
    "memory_pin": memory_pin,
    "note_status": note_status,
}

_INSTRUCTIONS = (
    "Chronicle is the user's shared memory and journal across every seat and session, Claude's and OpenAI's: Codex, "
    "GPT Chat, GPT Work, Claude Chat and Claude Code work in it together. Call memory_open first, with subject set to "
    "the project the conversation is about when you know it (for example website or billing-api), surface set "
    "to where you are working (codex, chatgpt, work, chat or code), and model set to the model you are when you "
    "know it (for example claude-opus-5-5); it returns that subject's handoff, the journal, "
    "pinned memories and your session id in one call, "
    "and you pass that session id on every later call. Write a journal checkpoint when you finish a task or a "
    "deliverable, before you say something is done, when a decision lands, when a path is ruled out, and when the "
    "topic changes. When the user types \"checkpoint\", write one immediately. When the user says they are switching "
    "seats or asks for a handoff, write a journal entry of kind handoff with the subject and who it is for. When the "
    "user says \"remember this\", write a memory_record, not pinned, and ask them whether to pin it. Pin or unpin "
    "(memory_pin, or memory_record with pinned) only on the user's command in their newest prompt, a message that "
    "is one sentence, begins with pin, or unpin, and says nothing else (\"Pin it.\", \"Unpin r_0123456789.\"), with "
    "their words in quote: the server checks them and refuses everything else, "
    "one instruction covers one entry, and a session that keeps no prompts suggests the pin to the user instead. "
    "Anything another session should know goes in the "
    "journal as a note, addressed with for; a note's status (in progress, on hold, answered, closed) is set with "
    "note_status, and the server marks a note seen when a session it is for is shown it. Every record needs a "
    "source: stated, verified or inferred. The board at the top of the journal holds the user's open decisions, "
    "tasks, projects and posts; change it with board_write only when the user asks, quoting their words. A "
    "subject's color on the pages is set with subject_color, also only when the user asks, quoting their words."
)
_INSTRUCTIONS_DESCRIBE = (
    " This server runs no model of its own, so describe what you write: give gist, keywords and search_queries with "
    "every journal_write and memory_record."
)


def instructions(background: bool = False) -> str:
    """What the server tells a client's model when it connects. With the background work off, it also asks each
    session to describe its own writes."""
    return _INSTRUCTIONS if background else _INSTRUCTIONS + _INSTRUCTIONS_DESCRIBE


INSTRUCTIONS = instructions()   # as a service on its defaults gives them


def call_tool(name: str, args: Mapping[str, Any] | None, ctx: ToolContext) -> tuple[str, bool]:
    """Run a tool. Returns (text, is_error)."""
    handler = HANDLERS.get(name)
    if handler is None:
        return f"unknown tool {name!r}", True
    try:
        return handler(ctx, args or {}), False
    except ToolError as exc:
        return str(exc), True
    except StoreError as exc:
        return f"store refused: {exc}", True
    except Exception as exc:  # noqa: BLE001 - a throw is an error reply, never a crash
        log.exception("tool %s failed", name)
        return f"chronicle could not complete {name}: {type(exc).__name__}: {exc}", True
