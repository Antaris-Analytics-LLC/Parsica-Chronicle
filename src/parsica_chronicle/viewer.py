"""The store viewer: read-only pages for a person to look at the store in a browser.

    GET /store                  what the store holds: by project, kind and source, written against auto, and how
                                many entries arrived each week
    GET /store/project?name=    one project's records and journal entries, newest first, a page at a time:
                                ?before=<id> for older ones, ?limit= for more or fewer; an empty name is the
                                entries no one gave a project, shown as general
    GET /store/entry/<id>       one record or journal entry, with everything the store holds about it: its fields,
                                how it was described, its versions, its links to other entries (the undone ones
                                too) and its sightings
    GET /store/search?q=        memory_search's ranking with explain on, so each hit shows what scored it;
                                ?project=, ?kind= (more than once), ?journal=0 and ?turns=1 narrow or widen it

Each page sits behind the journal page's login (the browser's own prompt with the token as the password, or
either token header), runs no script and loads nothing from elsewhere: its style is the one every page shares
(look.py), inline, and its fonts and pictures come from this service. Its search form is the one thing it sends,
back to this service. Every page only reads: none writes a row or queues a job. Every piece of text from the store
is escaped.
"""

from __future__ import annotations

import html
import json
import re
import urllib.parse
from datetime import datetime
from typing import Any, Mapping, Sequence

from . import colors, look
from . import passages as passage_rules
from .engine import Filters
from .engine.ranker import DORMANT_BELOW, is_auto, is_dormant, strength
from .render import counted, model_phrase, refused_entry
from .store import (JOURNAL_KINDS, LINK_KINDS, RECORD_KINDS, SEATS, SOURCES, TAG_MAX, Store, parse_iso,
                    short_session, utcnow)

PROJECT_PAGE_LIMIT = 50     # entries a project page shows when the address asks for no other number
PROJECT_PAGE_MAX = 200
SEARCH_LIMIT = 20
SEARCH_MAX = 50
QUERY_MAX = 500             # as memory_search
WEEKS = 26                  # the weeks the overview counts back from this one
SHORT = 280                 # characters of an entry's text in a list
DATES_UNDER = 9             # about how many weeks the chart names under its bars
SEARCH_HEADING = "Find Anything Kept"
_ENTRY_ID = re.compile(r"[rj]_[0-9a-f]{10}")
_WORD = re.compile(r"[a-z0-9][a-z0-9._-]{0,59}")      # a project's name, or a kind's, as a filter takes it

# A page may run no script, carry no style but the one every page shares (look.py), load fonts and pictures from
# this service alone, send its search form only back here, send no address on when a link is followed, and never
# be framed.
VIEWER_CSS = look.STYLE
VIEWER_CSP = look.policy("'self'")

esc = html.escape


class ViewerError(ValueError):
    """An address the viewer cannot answer: the message says what to change."""


# ---------------------------------------------------------------------- reading an address


def _one(params: Mapping[str, Sequence[str]], name: str) -> str:
    values = params.get(name) or []
    return values[-1] if values else ""


def _number(params: Mapping[str, Sequence[str]], name: str, default: int, highest: int) -> int:
    raw = _one(params, name).strip()
    if not raw:
        return default
    if not raw.isdigit() or not 1 <= int(raw) <= highest:
        raise ViewerError(f"{name} must be a whole number from 1 to {highest}")
    return int(raw)


def _switch(params: Mapping[str, Sequence[str]], name: str, default: bool) -> bool:
    raw = _one(params, name).strip().lower()
    if not raw:
        return default
    if raw in ("1", "on", "yes", "true"):
        return True
    if raw in ("0", "off", "no", "false"):
        return False
    raise ViewerError(f"{name} must be 1 or 0")


# ---------------------------------------------------------------------- pieces of a page


# The store's own tabs, under its heading: the overview, the pins with the pin log and the tags, and every tag.
TABS = (("overview", "Overview", "/store"), ("pins", "Pins and tags", "/store/pins"), ("tags", "Tags", "/store/tags"))


def _shell(title: str, base: str, body: Sequence[str], *, here: str = "store", tab: str | None = None,
           heading: str | None = None) -> str:
    """A page in the look every page shares (look.py): the way around at the top, with *here* marked; on the
    store's own pages its tabs, with *tab* marked; the page's heading, its *title* unless *heading* says otherwise;
    its body; and the foot."""
    if here == "search":
        eyebrow, tabs = "Search", ""
    else:
        links = []
        for key, label, path in TABS:
            mark = ' class="here" aria-current="page"' if key == tab else ""
            links.append(f'<a{mark} href="{esc(base + path)}">{label}</a>')
        eyebrow, tabs = "Store", f'<nav class="tabs" aria-label="The store">{"".join(links)}</nav>'
    return "\n".join([
        *look.head(title), "<body>", '<div class="wrap">', look.header(base, here), "<header>",
        f'<p class="eyebrow">{eyebrow}</p>', f"<h1>{esc(heading or title)}</h1>", tabs, "</header>", "<main>", *body,
        "</main>", look.footer(), "</div>", "</body>", "</html>",
    ]) + "\n"


def _when(stamp: Any) -> str:
    when = parse_iso(stamp) if stamp else None
    return f"{when:%Y-%m-%d %H:%M} UTC" if when else "undated"


def _entry_href(base: str, entry_id: str) -> str:
    return f"{base}/store/entry/{urllib.parse.quote(entry_id, safe='')}"


def _project_href(base: str, name: str, before: str | None = None, limit: int | None = None) -> str:
    query = {"name": name}
    if before:
        query["before"] = before
    if limit and limit != PROJECT_PAGE_LIMIT:
        query["limit"] = str(limit)
    return f"{base}/store/project?{urllib.parse.urlencode(query)}"


def _project_label(name: str) -> str:
    """A project's name as a page shows it. The entries no one gave a project are kept with none, and shown as
    general, apart from a project someone named general."""
    return name or "general (no project given)"


def _project_link(base: str, name: str, paint: Mapping[str, str]) -> str:
    """A project as a link to its page, in its subject's color, the one *paint* (Store.subject_colors) names, and
    gray when it names none (colors.css_class)."""
    return (f'<a class="subject {colors.css_class(paint.get(name))}" href="{esc(_project_href(base, name))}">'
            f'{esc(_project_label(name))}</a>')


def _entry_link(base: str, entry_id: str) -> str:
    return f'<a href="{esc(_entry_href(base, entry_id))}">{esc(entry_id)}</a>'


def _short(text: Any, limit: int = SHORT) -> str:
    flat = " ".join(str(text or "").split())
    return flat if len(flat) <= limit else flat[:limit - 1].rstrip() + "…"


def _tags(values: Any) -> str:
    items = [str(v) for v in (values or []) if str(v).strip()]
    return "".join(f'<span class="tag">{esc(v)}</span>' for v in items) or '<span class="dim">none</span>'


# In a table only a word longer than this may break. A table sizes its columns by their words, and a cell that may break
# any word lets its column narrow to one letter, so ordinary words broke in the middle (memory_p/in, releas/e). Each
# longer word in a word column is marked, and the sheet breaks it alone (.long); every other word keeps whole.
LONG_WORD = 20
_TAG = re.compile(r"(<[^>]*>)")                   # a tag, with its attributes: never looked inside
_RUN = re.compile(r"[^ \t\n\r]+")                 # a word: what stands between the spaces a page breaks a line at


def _breakable(cell: str) -> str:
    """A cell's HTML with each word of its text longer than LONG_WORD letters, as the page shows them, marked long.
    Only the text between tags is read, never a tag or an attribute (a link's address, a title), and a word is marked
    whole, so an escaped letter such as &amp; is never split; it counts as the one letter it shows."""
    parts = _TAG.split(cell)                        # the text at even places, the tags at odd ones
    for i in range(0, len(parts), 2):
        parts[i] = _RUN.sub(lambda m: (f'<span class="long">{m.group(0)}</span>'
                                       if len(html.unescape(m.group(0))) > LONG_WORD else m.group(0)), parts[i])
    return "".join(parts)


def _project_chip(base: str, name: str, paint: Mapping[str, str]) -> str:
    """A project's link where it stands outside a table: on an entry's page, in a search hit and in the nearest
    projects a search names. A name longer than LONG_WORD letters is marked as a table's word columns mark theirs,
    so the sheet lays its chip out the same way (.subject:has(.long)) and the name takes the lines a plain link
    would: at 320 wide a 60-letter name took 3 lines in the chip's own type and room, and takes 2 (measured in
    Chromium)."""
    return _breakable(_project_link(base, name, paint))


def _table(head: Sequence[str], rows: Sequence[Sequence[str]], numbers: Sequence[int] = (),
           words: Sequence[int] = ()) -> str:
    """A table whose cells are already HTML; the columns in *numbers* are aligned as figures. Every cell keeps its
    words whole, so no id, date or kind is broken in the middle. The columns in *words* hold names or free text (a
    project, a tag, an entry's text, the user's words, a reason): each word in them longer than LONG_WORD letters is
    marked, and breaks where it must."""
    def cell(tag: str, i: int, value: str) -> str:
        if i in numbers:
            return f'<{tag} class="n">{value}</{tag}>'
        return f'<td class="w">{_breakable(value)}</td>' if tag == "td" and i in words else f"<{tag}>{value}</{tag}>"
    out = ['<div class="wide"><table>', "<tr>" + "".join(cell("th", i, esc(h)) for i, h in enumerate(head)) + "</tr>"]
    out += ["<tr>" + "".join(cell("td", i, v) for i, v in enumerate(row)) + "</tr>" for row in rows]
    out.append("</table></div>")
    return "\n".join(out)


def _fields(pairs: Sequence[tuple[str, str]]) -> str:
    """A list of names and values; each value is already HTML."""
    return "<dl>" + "".join(f"<dt>{esc(name)}</dt><dd>{value}</dd>" for name, value in pairs) + "</dl>"


def _written_by(row: Mapping[str, Any]) -> str:
    return "the background work, from a conversation (tagged auto)" if is_auto(row) else "a session"


# How the model that wrote an entry is known (store.MODEL_FROM), as the store viewer says it.
_MODEL_HOW = {
    "write": "the session said, with the write",
    "open": "the session said, when it opened",
    "client": "its client reported it",
    "background": "it answered the background work",
}


def _model_cell(row: Mapping[str, Any]) -> str:
    """An entry's model row: the model, and how that is known, or that none is recorded."""
    model = row.get("model")
    if not model:
        return ('<span class="dim">not recorded: written before Chronicle kept models, or by a session that never '
                "named one</span>")
    how = row.get("model_from")
    if how == "client":
        client = {"code": "Claude Code", "codex": "Codex"}.get(str(row.get("surface") or ""), "its client")
        words = f"as {client} reported it"
    elif how == "background":
        words = "the model that answered the background work"
        if row.get("prompt_version"):
            words += f", with prompt {row['prompt_version']}"
    elif how in ("write", "open"):
        words = "as the session said" + (" with this write" if how == "write" else " when it opened")
    else:
        words = ""
    return esc(str(model)) + (f' <span class="dim">({esc(words)})</span>' if words else "")


# ---------------------------------------------------------------------- the overview


def overview_page(store: Store, *, base: str, now: datetime | None = None) -> str:
    """GET /store."""
    view = store.overview(weeks=WEEKS, now=now)
    paint = store.subject_colors()
    records, journal = view["records"], view["journal"]
    total = records["all"] + journal["all"]
    since = f", the first written {_when(view['first'])}" if view["first"] else ""
    body = [f'<p class="summary">{_entries(total)}: {_holds(records["all"], journal["all"])}{esc(since)}.</p>',
            _tiles(((records["all"], "Records"), (journal["all"], "Journal entries"), (records["pinned"], "Pinned"),
                    (view["sessions"], "Sessions")))]

    body.append("<h2>Week by week</h2>")
    body.append('<p class="dim">Entries written each week, records and journal entries together, each week from '
                "Monday in UTC. This week, not over yet, is the lighter bar. Point at a bar for its numbers.</p>")
    body += _weeks_chart(view["weeks"])
    rows = [(esc(week), f"{r:,}", f"{j:,}") for week, r, j in reversed(view["weeks"])]
    body.append('<details class="more"><summary>The numbers, week by week</summary>'
                + _table(("week from Monday (UTC)", "records", "journal entries"), rows, numbers=(1, 2))
                + "</details>")

    body.append("<h2>Written and auto</h2>")
    body.append(_table(
        ("", "written by a session", "auto", "all"),
        [("Records", f'{records["all"] - records["auto"]:,}', f'{records["auto"]:,}', f'{records["all"]:,}'),
         ("Journal entries", f'{journal["all"] - journal["auto"]:,}', f'{journal["auto"]:,}', f'{journal["all"]:,}')],
        numbers=(1, 2, 3)))
    body.append('<p class="dim">An auto entry is one the background work wrote from a conversation; '
                "it carries the tag auto.</p>")

    body.append("<h2>By project</h2>")
    body.append(_table(("project", "records", "journal entries", "all"),
                       [(_project_link(base, name, paint), f"{r:,}", f"{j:,}", f"{r + j:,}")
                        for name, r, j in view["projects"]],
                       numbers=(1, 2, 3), words=(0,)) if view["projects"] else '<p class="dim">Nothing yet.</p>')

    body.append("<h2>By kind</h2>")
    kinds = [(f"record: {k}", f'{records["kinds"].get(k, 0):,}') for k in RECORD_KINDS]
    kinds += [(f"journal: {k}", f'{journal["kinds"].get(k, 0):,}') for k in JOURNAL_KINDS]
    body.append(_table(("kind", "entries"), [(esc(k), n) for k, n in kinds], numbers=(1,)))

    body.append("<h2>Records by source</h2>")
    body.append(_table(("source", "records"), [(esc(s), f'{records["sources"].get(s, 0):,}') for s in SOURCES],
                       numbers=(1,)))

    body.append("<h2>More about the records</h2>")
    body.append(_table(("", "records"), [
        ("pinned", f'{records["pinned"]:,}'),
        ("superseded by a newer version", f'{records["superseded"]:,}'),
        ("seen more than once", f'{records["repeated"]:,}'),
        ("dormant: strength below 0.1, so left out of search until seen or used again",
         f'{sum(1 for row in store.strength_rows() if is_dormant("record", row, now or utcnow())):,}'),
    ], numbers=(1,)))

    body.append("<h2>Links between entries</h2>")
    links = view["links"]
    if not any(links["live"].values()) and not links["undone"]:
        body.append('<p class="dim">No entry is linked to another yet.</p>')
    else:
        rows = [(esc(kind), f'{links["live"][kind]:,}') for kind in LINK_KINDS]
        rows.append(('<span class="dim">undone, kept on record</span>', f'{links["undone"]:,}'))
        body.append(_table(("link", "live"), rows, numbers=(1,)))

    body.append("<h2>Models that wrote the store</h2>")
    rows = [(esc(m["model"]) if m["model"] else '<span class="dim">not recorded</span>',
             esc(_MODEL_HOW.get(m["model_from"] or "", "")), f'{m["records"]:,}', f'{m["journal"]:,}')
            for m in view["models"]]
    body.append(_table(("model", "known how", "records", "journal entries"), rows, numbers=(2, 3), words=(0,)))
    body.append('<p class="dim">An entry written before Chronicle kept models, or by a session that never named '
                "one, has none recorded. A session's word about its own model can be wrong; a client's report and "
                "the background work's are what the client and the service saw.</p>")

    body.append("<h2>Also kept</h2>")
    board_counts = store.board_counts()
    nokeep = store.nokeep_counts()
    body.append(_table(("", "count"), [
        ("sessions", f'{view["sessions"]:,}'),
        ("sightings: a repeat of a record, logged where it came from", f'{view["sightings"]:,}'),
        ("conversation copies: Claude Code turns", f'{view["turns"]:,}'),
        ("conversation copies: older turns, archived", f'{view["turns_archived"]:,}'),
        ("conversation copies: Codex turns", f'{view["codex_turns"]:,}'),
        ("conversation copies: turns marked not to keep (#nokeep), their text never stored or since removed",
         f'{nokeep["turns"]:,}'),
        ("sessions marked not to keep (#no-session)", f'{nokeep["sessions"]:,}'),
        ("page snapshots, kept from the retired working page", f'{view["pages"]:,}'),
        (f'passages, cut from the {_entries(view["passages"]["entries"])} over {passage_rules.OVER:,} characters '
         f"({passage_rules.VERSION})", f'{view["passages"]["passages"]:,}'),
        ("board items open, on the journal's board", f'{board_counts["open"]:,}'),
        ("board items closed: off the board, kept on record", f'{board_counts["closed"]:,}'),
    ], numbers=(1,)))
    return _shell("The store", base, body, tab="overview", heading="Everything Chronicle Keeps")


def _tiles(pairs: Sequence[tuple[int, str]]) -> str:
    """Numbers to take in at a glance, each over what it counts."""
    return ('<div class="stats">' + "".join(f'<div class="stat"><div class="num">{n:,}</div>'
                                            f'<p class="caps dim">{esc(label)}</p></div>' for n, label in pairs)
            + "</div>")


def _entries(count: int) -> str:
    """A count of entries as a page says it, a count of one in the singular: "1 entry", "1,204 entries"."""
    return counted(count, "entry", "entries")


def _holds(records: int, journal: int) -> str:
    """What a store or a week holds as a page says it, its records and its journal entries, a count of one in the
    singular: "1 record and 2 journal entries"."""
    return f"{counted(records, 'record')} and {counted(journal, 'journal entry', 'journal entries')}"


def _week_name(week: str) -> str:
    """A week's Monday as the chart names it: the day of the month, then the month's short name."""
    try:
        day = datetime.strptime(week, "%Y-%m-%d")
    except ValueError:
        return week
    return f"{day.day} {day:%b}"


def _weeks_chart(weeks: Sequence[tuple[str, int, int]]) -> list[str]:
    """The weeks as bars, the oldest first and this week, not over yet, last and lighter. A bar's height is one of
    the shared style sheet's classes (look.BAR_STEPS), since a page carries no style of its own; its numbers are in
    its title, which a browser shows when it is pointed at; the tallest bar and this week's are labeled; every few
    weeks are named under the bars, this one always, and on a phone every other name gives way (class minor), so
    none runs into the next. The table after the chart holds every number."""
    if not weeks:
        return []
    totals = [r + j for _week, r, j in weeks]
    most, last = max(totals), len(weeks) - 1
    every = max(1, -(-len(weeks) // DATES_UNDER))
    cols, names = [], []
    for i, (week, r, j) in enumerate(weeks):
        total, now = totals[i], i == last
        level = round(look.BAR_STEPS * total / most) if most else 0
        level = max(level, 1) if total else 0
        said = f"Week from {_week_name(week)}{', so far' if now else ''}: {_entries(total)}, {_holds(r, j)}"
        value = f'<span class="val">{total:,}</span>' if total and (total == most or now) else ""
        cols.append(f'<div class="col" title="{esc(said)}">{value}'
                    f'<div class="b h{level}{" part" if now else ""}"></div></div>')
        named = (last - i) % every == 0
        minor = ' class="minor"' if named and (last - i) % (2 * every) else ""
        names.append(f"<span{minor}>{esc(_week_name(week)) if named else ''}</span>")
    busiest = weeks[totals.index(most)][0]
    summary = (f"Entries written each week for the last {len(weeks)} weeks, the most {most:,} in the week from "
               f"{_week_name(busiest)}, and {totals[-1]:,} so far this week")
    return [f'<div class="chart" role="img" aria-label="{esc(summary)}"><div class="bars">{"".join(cols)}</div></div>',
            f'<div class="xl" aria-hidden="true">{"".join(names)}</div>']


# ---------------------------------------------------------------------- a project


def project_page(store: Store, params: Mapping[str, Sequence[str]], *, base: str) -> str:
    """GET /store/project?name=."""
    name = _one(params, "name").strip()
    limit = _number(params, "limit", PROJECT_PAGE_LIMIT, PROJECT_PAGE_MAX)
    before = _one(params, "before").strip() or None
    if before and not _ENTRY_ID.fullmatch(before):
        raise ViewerError("before must be an entry's id, as the Older entries link gives it")
    try:
        entries, more = store.project_entries(name, before=before, limit=limit)
    except KeyError:
        raise ViewerError("before names no entry in the store") from None
    label = _project_label(name)
    body = []
    if before:
        body.append(f'<p><a href="{esc(_project_href(base, name, limit=limit))}">Back to the newest</a></p>')
    if not entries:
        body.append(f'<p class="dim">No {"older " if before else ""}entries.</p>')
    rows = []
    for entry in entries:
        what = f'{"record" if entry["tbl"] == "record" else "journal"}: {entry["kind"]}'
        if entry.get("source"):
            what += f', {entry["source"]}'
        if is_auto(entry):
            what += ", auto"
        if entry.get("pinned"):
            what += ", pinned"
        rows.append((esc(_when(entry["created_at"])), _entry_link(base, entry["id"]), esc(what),
                     esc(_short(entry["text"]))))
    if rows:
        body.append(_table(("written", "id", "what", "text"), rows, words=(3,)))
    if more:
        older = _project_href(base, name, before=entries[-1]["id"], limit=limit)
        body.append(f'<p><a href="{esc(older)}">Older entries</a></p>')
    return _shell(f"Project: {label}", base, body)


# ---------------------------------------------------------------------- one entry


def _description(row: Mapping[str, Any]) -> list[str]:
    """How an entry was described for search: its gist, keywords and questions, and by what."""
    out = ["<h2>How it was described for search</h2>"]
    raw = row.get("enrichment")
    meta: dict[str, Any] = {}
    if raw:
        try:
            meta = json.loads(raw) if isinstance(raw, str) else dict(raw)
        except (TypeError, ValueError):
            meta = {}
    if not (row.get("gist") or row.get("keywords") or row.get("search_queries") or meta):
        out.append('<p class="dim">Not described yet.</p>')
        return out
    by = "its own session" if meta.get("by") == "session" else (meta.get("model") or "unknown")
    pairs = [("gist", esc(row.get("gist") or "") or '<span class="dim">none</span>'),
             ("keywords", _tags(str(row.get("keywords") or "").splitlines())),
             ("questions it answers", "<br>".join(esc(q) for q in str(row.get("search_queries") or "").splitlines() if q)
              or '<span class="dim">none</span>'),
             ("described by", esc(str(by)))]
    for key, label in (("requested_model", "model asked for"), ("prompt_version", "prompt"), ("effort", "effort")):
        if meta.get(key):
            pairs.append((label, esc(str(meta[key]))))
    pairs.append(("described", esc(_when(row.get("enriched_at"))) if row.get("enriched_at") else '<span class="dim">no time kept</span>'))
    out.append(_fields(pairs))
    if meta:
        out.append("<details><summary>Everything kept about how it was described</summary>"
                   f"<pre>{esc(json.dumps(meta, indent=2, ensure_ascii=False, sort_keys=True))}</pre></details>")
    return out


# How a link reads from each of its two entries: from the one that makes the claim, and from the one it is about.
_LINK_WORDS = {
    "updates": ("updates", "is updated by"),
    "challenges": ("challenges", "is challenged by"),
    "related": ("is related to", "is related to"),
    "supports": ("supports", "is supported by"),
    "summarizes": ("summarizes", "is summarized by"),
}


def _check_note(model: str | None, link: Mapping[str, Any]) -> str:
    """The model that confirmed or undid a link, and the version of the prompt it was checked with, in brackets."""
    parts = [str(model)] if model else []
    if link.get("checked_prompt"):
        parts.append(f'prompt {link["checked_prompt"]}')
    return f' ({", ".join(parts)})' if parts else ""


def _links(links: Sequence[Mapping[str, Any]], base: str) -> list[str]:
    """The Links section of an entry's page: the live links, then the undone ones, which stay on record."""
    out = ["<h2>Links</h2>"]
    if not links:
        return out + ['<p class="dim">No link joins this entry to another.</p>']
    rows = []
    for link in links:
        words = _LINK_WORDS[link["kind"]][0 if link["direction"] == "from" else 1]
        made = f'{link["proposed_by"]}, {link["source"]}, {_when(link.get("created_at"))}'
        if link.get("session"):
            made += f' (session {link["session"]}' + (f', {link["model"]})' if link.get("model") else ")")
        if link.get("reversed_at"):
            state = f'undone by the {link["reversed_by"]}, {_when(link["reversed_at"])}'
            state += _check_note(link.get("reversed_model"), link)
            if link.get("reversed_basis"):
                state += f': {link["reversed_basis"]}'
            state = f'<span class="dim">{esc(state)}</span>'
        elif link.get("confirmed_at"):
            state = f'live, confirmed by the {link["confirmed_by"]}, {_when(link["confirmed_at"])}'
            state += _check_note(link.get("confirmed_model"), link)
            if link.get("confirmed_basis"):
                state += f': {link["confirmed_basis"]}'
            state = esc(state)
        else:
            state = "live"
        rows.append((f'this entry {esc(words)} {_entry_link(base, link["other"])}', esc(made),
                     esc(str(link.get("basis") or "")), state))
    out.append(_table(("link", "proposed by", "why", "now"), rows, words=(2, 3)))
    out.append('<p class="dim">An undone link is kept on record and changes nothing. A live update or challenge '
               "sets where the two sit in search; no other kind of link changes how search ranks.</p>")
    return out


_BREAK_WORDS = {"paragraph": "a paragraph's end", "line": "a line's end", "sentence": "a sentence's end",
                "word": "a space between words", "none": "no break near: cut within a run of characters"}


def _passages(store: Store, entry_id: str, text: str) -> list[str]:
    """An entry's passages (passages.py), when its text is long enough to have them."""
    cut = store.passages_of([entry_id]).get(entry_id)
    if not cut:
        return []
    rows = [(f"{n:,}", f"{start:,} to {end:,}", f"{end - start:,}",
             esc("the start" if start == 0 else _BREAK_WORDS[passage_rules.kind_at(text, start)]),
             esc(_short(text[start:end].strip(), 160))) for n, start, end in cut]
    return ["<h2>Passages</h2>",
            _table(("passage", "characters", "length", "starts after", "opens with"), rows, numbers=(0, 2),
                   words=(4,)),
            f'<p class="dim">The text runs over {passage_rules.OVER:,} characters, so the rules {passage_rules.VERSION} '
            "cut it into passages of about 1,000. Search scores it by its best passage and shows that one.</p>"]


def entry_page(store: Store, entry_id: str, *, base: str) -> str | None:
    """GET /store/entry/<id>: None when the store has no such entry."""
    if not _ENTRY_ID.fullmatch(entry_id):
        return None
    record = store.get_record(entry_id) if entry_id.startswith("r_") else None
    entry = record or (store.get_journal(entry_id) if entry_id.startswith("j_") else None)
    if entry is None:
        return None
    paint = store.subject_colors()                  # only once the entry is there: a 404 reads nothing more
    project = str(entry.get("subject") or "")
    who = ", ".join(str(entry[k]) for k in ("surface", "seat") if entry.get(k))
    pairs = [("id", esc(entry_id)),
             ("kind", esc(f'{"record" if record else "journal"}: {entry["kind"]}')),
             ("project", _project_chip(base, project, paint)),
             ("written", esc(_when(entry.get("created_at")))),
             ("written by", esc(_written_by(entry))),
             ("model", _model_cell(entry)),
             ("session", esc(str(entry.get("session") or "unknown")) + (f' <span class="dim">({esc(who)})</span>' if who else ""))]
    if record:
        pairs.insert(2, ("source", esc(str(record["source"]))))
        pairs.append(("pinned", "yes" if record.get("pinned") else "no"))
        pairs.append(("seen", counted(int(record.get("sighting_count") or 1), "time")
                              + (f', last {esc(_when(record["last_sighted"]))}' if record.get("last_sighted") else "")))
        value, how = strength(record, utcnow())
        pairs.append(("strength", f"never dormant: {esc(how)}" if value is None
                      else esc(how) + f' <span class="dim">(dormant below {DORMANT_BELOW}: left out of search until '
                                      "it is seen or used again)</span>"
                      + (' <strong>dormant</strong>' if value < DORMANT_BELOW else "")))
        uses = int(record.get("use_count") or 0)
        pairs.append(("used", (counted(uses, "time")
                               + (f', last {esc(_when(record["last_used"]))}' if record.get("last_used") else ""))
                              if uses else '<span class="dim">never: no later entry names it, and no session has '
                                           "asked for it by its id</span>"))
        if record.get("refs"):
            pairs.append(("refs", "<br>".join(esc(str(r)) for r in record["refs"])))
        if record.get("origin_file"):
            pairs.append(("imported from", esc(f'{record["origin_file"]}, line {record.get("origin_line")}')))
        if record.get("system"):
            pairs.append(("kept as", esc(f'a {record["system"]} snapshot')))
    else:
        if entry.get("for_"):
            pairs.append(("for", esc(str(entry["for_"]))))
        if entry.get("turns_from") is not None:
            pairs.append(("turns", esc(f'{entry["turns_from"]} to {entry.get("turns_to")}')))
    pairs.append(("tags", _tags(entry.get("tags"))))
    version = f' <span class="dim">({esc(str(entry["categories_version"]))})</span>' if entry.get("categories_version") else ""
    pairs.append(("categories", _tags(entry.get("categories")) + version))

    body = [_fields(pairs), "<h2>Text</h2>", f'<pre>{esc(str(entry.get("text") or ""))}</pre>']
    body += _passages(store, entry_id, str(entry.get("text") or ""))
    body += _description(entry)
    if record:
        chain = store.revision_chain(entry_id)
        body.append("<h2>Versions</h2>")
        if len(chain) == 1:
            body.append('<p class="dim">This is the only version.</p>')
        else:
            items = []
            for i, version_row in enumerate(chain):
                marks = []
                if version_row["id"] == entry_id:
                    marks.append("this one")
                if i == len(chain) - 1:
                    marks.append("current")
                mark = f' <span class="dim">({", ".join(marks)})</span>' if marks else ""
                here = ' class="here"' if version_row["id"] == entry_id else ""
                items.append(f'<li{here}>'
                             f'{_entry_link(base, version_row["id"])} {esc(_when(version_row.get("created_at")))}{mark}: '
                             f'{esc(_short(version_row.get("text"), 160))}</li>')
            body.append('<ul class="versions">' + "".join(items) + "</ul>")
            body.append('<p class="dim">Each version supersedes the one above it; the last is current.</p>')
    body += _links(store.links_for(entry_id), base)
    log, _total = store.pin_log(entry=entry_id, limit=200)
    if log:
        body.append("<h2>Pins</h2>")
        body.append(_table(_LOG_HEAD, [_log_row(row, base, paint) for row in log], words=_LOG_WORDS))
    if record:
        sightings = store.sightings(entry_id)
        body.append("<h2>Sightings</h2>")
        if not sightings:
            body.append('<p class="dim">Never written again since it was stored.</p>')
        else:
            rows = [(esc(_when(s.get("created_at"))), esc(str(s.get("how") or "")),
                     esc("" if s.get("similarity") is None else f'{float(s["similarity"]):.2f}'),
                     esc(", ".join(str(s[k]) for k in ("session", "surface", "model") if s.get(k))),
                     esc(str(s.get("source") or "")),
                     esc(_short(s.get("text"), 200)) if s.get("text") else '<span class="dim">the same words</span>')
                    for s in sightings]
            body.append(_table(("when", "how", "alike", "session", "source", "wording"), rows, numbers=(2,),
                               words=(3, 5)))
    title = f'{"Record" if record else "Journal entry"} {entry_id}'
    return _shell(title, base, body)


# ---------------------------------------------------------------------- pins and tags

_LOG_HEAD = ("when", "what", "entry", "the user's words", "turn", "session", "model", "why refused")
_LOG_WORDS = (1, 3, 6, 7)           # what (with a pin's project), the user's words, the model, why refused
_LOG_WHAT = {"pin": "pinned", "unpin": "unpinned", "refused": "refused"}
PINS_LOG_LIMIT = 100
TAG_PAGE_LIMIT = 50
TAGS_TOP = 30               # the most used tags the Pins and tags page shows
TAGS_PAGE_LIMIT = 200       # tags on one page of /store/tags


def _who(row: Mapping[str, Any]) -> str:
    """The session and surface of a pin event or a refused try, as text."""
    who = short_session(row.get("session")) if row.get("session") else "no session"
    if row.get("surface"):
        who += f" ({row['surface']})"
    if row.get("caller") and row.get("caller") != row.get("surface"):
        who += f", called from {SEATS.get(str(row['caller']), str(row['caller']))}"
    return who


def _words(row: Mapping[str, Any] | None) -> str:
    """The user's words a pin was made on, as HTML: the quote, and the sentence it sat in when that says more."""
    if not row or not row.get("quote"):
        return '<span class="dim">none on record</span>'
    words = f"“{esc(str(row['quote']))}”"
    if row.get("sentence") and str(row["sentence"]).strip(" .") != str(row["quote"]).strip(" ."):
        words += f'<div class="dim">in: {esc(_short(row["sentence"], 300))}</div>'
    return words


def _log_row(row: Mapping[str, Any], base: str, paint: Mapping[str, str]) -> tuple[str, ...]:
    """One line of the pin log: a pin, an unpin, a moved pin or a refused try."""
    if row["kind"] == "moved":
        other = _entry_link(base, str(row["moved"]))
        what = f"pin moved here from {other}" if row["action"] == "pin" else f"pin moved to {other}"
    elif row["kind"] == "refused":
        what = f"refused {esc(str(row['action']))}, by {esc(str(row.get('tool') or ''))}"
    else:
        what = esc(_LOG_WHAT[row["kind"]])
        if row.get("project"):
            what += f" for {_project_link(base, str(row['project']), paint)}"
    entry = (_entry_link(base, str(row["entry"])) if row.get("entry")
             else f'<span class="dim">{esc(refused_entry(row))}</span>')
    return (esc(_when(row.get("at"))), what, entry, _words(row),
            esc("" if row.get("turn") is None else str(row["turn"])), esc(_who(row)),
            esc(str(row.get("model") or "")), esc(str(row.get("reason") or "")))


def pins_page(store: Store, params: Mapping[str, Sequence[str]], *, base: str) -> str:
    """GET /store/pins: everything pinned now with the user's words beside it, the log of every pin, unpin, moved
    pin and refused try, and every tag in use. Read only. Narrowed by project and kind (what is pinned) and by
    what, session, surface, model and since (the log)."""
    project = _one(params, "project").strip().lower()
    if project and not _WORD.fullmatch(project):
        raise ViewerError("project must be a project's name: letters, digits, dots, dashes and underscores")
    kind = _one(params, "kind").strip().lower()
    if kind and kind not in RECORD_KINDS + JOURNAL_KINDS:
        raise ViewerError(f"kind must be one of {', '.join(RECORD_KINDS + JOURNAL_KINDS)}")
    what = _one(params, "what").strip().lower()
    if what and what not in store.PIN_LOG_KINDS:
        raise ViewerError(f"what must be one of {', '.join(store.PIN_LOG_KINDS)}")
    session, model = _one(params, "session").strip(), _one(params, "model").strip()
    surface = _one(params, "surface").strip().lower()
    since = _one(params, "since").strip()
    for name, value in (("session", session), ("model", model), ("surface", surface)):
        if len(value) > 200 or any(ord(ch) < 32 for ch in value):
            raise ViewerError(f"{name} is not a {name}'s name")
    if since and not re.fullmatch(r"\d{4}-\d{2}-\d{2}", since):
        raise ViewerError("since must be a date, as 2026-01-15")
    page = _number(params, "page", 1, 10_000)
    paint = store.subject_colors()                  # only after every check: a refused request reads nothing more

    pins = [pin for pin in store.pins_now()
            if (not kind or pin["kind"] == kind)
            and (not project or project in (str((pin.get("pin") or {}).get("project") or ""),
                                            str(pin.get("subject") or "")))]
    current = [pin for pin in pins if not pin.get("superseded_by")]
    replaced = [pin for pin in pins if pin.get("superseded_by")]

    def pin_row(pin: Mapping[str, Any]) -> tuple[str, ...]:
        event = pin.get("pin") or {}
        where = str(event.get("project") or pin.get("subject") or "")
        return (_entry_link(base, pin["id"]), esc(f'{pin["table"]}: {pin["kind"]}'), _project_link(base, where, paint),
                esc(_when(pin.get("created_at"))[:10]), esc(_short(pin.get("text"), 160)),
                esc(_when(event.get("at"))) if event else '<span class="dim">no event</span>', _words(event),
                esc("" if event.get("turn") is None else str(event["turn"])), esc(_who(event)) if event else "",
                esc(str(event.get("model") or "")))

    head = ("entry", "kind", "project", "written", "text", "pinned", "the user's words", "turn", "session", "model")
    kinds = "".join(f'<option value="{esc(k)}"{" selected" if k == kind else ""}>{esc(k)}</option>'
                    for k in RECORD_KINDS + JOURNAL_KINDS)
    body = ["<h2>Pinned now</h2>",
            f'<form class="search" method="get" action="{esc(base)}/store/pins">'
            f'<input type="text" name="project" value="{esc(project)}" maxlength="60" aria-label="Only this project" '
            'placeholder="any project">'
            f'<select name="kind" aria-label="Only this kind"><option value="">any kind</option>{kinds}</select>'
            '<button type="submit">Show</button></form>',
            f"<p>{len(current):,} pinned" + (f", and {len(replaced):,} more that "
                                             f"{'was' if len(replaced) == 1 else 'were'} replaced" if replaced else "")
            + ". Every opening carries the pinned ones.</p>"]
    without = sum(1 for pin in current if not (pin.get("pin") or {}).get("quote"))
    if without:
        said = "has no words on record: it was" if without == 1 else "have no words on record: they were"
        body.append(f'<p class="dim">{without:,} of them {said} pinned before pins were kept on record, or by an '
                    f"import. Pinning {'it' if without == 1 else 'one'} again on your words puts your words on it.</p>")
    body.append(_table(head, [pin_row(pin) for pin in current], words=(2, 4, 6, 9)) if current
                else '<p class="dim">Nothing is pinned.</p>')
    if replaced:
        body.append("<h2>Pinned, and replaced since</h2>")
        body.append('<p class="dim">Another record has replaced each of these, so no opening shows them. They stay '
                    "marked as pinned until they are unpinned.</p>")
        body.append(_table(head, [pin_row(pin) for pin in replaced], words=(2, 4, 6, 9)))

    rows, total = store.pin_log(kind=what or None, session=session or None, surface=surface or None,
                                model=model or None, since=f"{since}T00:00:00.000000Z" if since else None,
                                limit=PINS_LOG_LIMIT, offset=(page - 1) * PINS_LOG_LIMIT)
    options = "".join(f'<option value="{esc(k)}"{" selected" if k == what else ""}>{esc(k)}</option>'
                      for k in store.PIN_LOG_KINDS)
    body += ['<h2 id="log">The pin log</h2>',
             f'<form class="search" method="get" action="{esc(base)}/store/pins#log">'
             f'<select name="what" aria-label="Only these"><option value="">every kind</option>{options}</select>'
             f'<input type="text" name="session" value="{esc(session)}" maxlength="200" aria-label="Only this session" '
             'placeholder="any session">'
             f'<input type="text" name="surface" value="{esc(surface)}" maxlength="20" aria-label="Only this surface" '
             'placeholder="any surface">'
             f'<input type="text" name="model" value="{esc(model)}" maxlength="200" aria-label="Only this model" '
             'placeholder="any model">'
             f'<input type="text" name="since" value="{esc(since)}" maxlength="10" aria-label="Since this date" '
             'placeholder="since 2026-01-15">'
             '<button type="submit">Show</button></form>',
             f"<p>{total:,} in all: every pin, unpin, moved pin and refused try, newest first.</p>"]
    body.append(_table(_LOG_HEAD, [_log_row(row, base, paint) for row in rows], words=_LOG_WORDS) if rows
                else '<p class="dim">Nothing matches.</p>')
    if page * PINS_LOG_LIMIT < total:
        query = {name: value for name, value in (("what", what), ("session", session), ("surface", surface),
                                                 ("model", model), ("since", since), ("project", project),
                                                 ("kind", kind)) if value}
        query["page"] = str(page + 1)
        body.append(f'<p><a href="{esc(base)}/store/pins?{esc(urllib.parse.urlencode(query))}#log">Older</a></p>')

    tags = store.tags_in_use()
    body.append('<h2 id="tags">Tags</h2>')
    if not tags:
        body.append('<p class="dim">No entry carries a tag.</p>')
    else:
        here = "It is" if len(tags) == 1 else f"The {min(len(tags), TAGS_TOP)} most used are"
        body.append(f'<p>{counted(len(tags), "tag")} {"is" if len(tags) == 1 else "are"} in use. {here} here; '
                    f'<a href="{esc(base)}/store/tags">every tag</a> is on its own page, where a tag can be looked '
                    "for by its letters.</p>")
        body.append(_tag_table(tags[:TAGS_TOP], base))
    return _shell("Pins and tags", base, body, tab="pins")


def _tag_table(tags: Sequence[Mapping[str, Any]], base: str) -> str:
    """Tags with how many records and journal entries carry each; a tag opens the entries that carry it."""
    return _table(("tag", "records", "journal entries"), [
        (f'<a href="{esc(base)}/store/tag?{esc(urllib.parse.urlencode({"name": item["tag"]}))}">'
         f'{esc(item["tag"])}</a>', esc(f'{item["records"]:,}'), esc(f'{item["journal"]:,}')) for item in tags],
        numbers=(1, 2), words=(0,))


def tags_page(store: Store, params: Mapping[str, Sequence[str]], *, base: str) -> str:
    """GET /store/tags: every tag any entry carries, the most used first, TAGS_PAGE_LIMIT to a page, narrowed to
    the tags that hold the letters in q."""
    wanted = _one(params, "q").strip().lower()
    if len(wanted) > TAG_MAX or any(ord(ch) < 32 or ord(ch) == 127 for ch in wanted):
        raise ViewerError(f"q is {TAG_MAX} characters at most and holds no line break")
    page = _number(params, "page", 1, 10_000)
    tags = [item for item in store.tags_in_use() if wanted in item["tag"]]
    shown = tags[(page - 1) * TAGS_PAGE_LIMIT:page * TAGS_PAGE_LIMIT]
    one = len(tags) == 1
    body = [f'<form class="search" method="get" action="{esc(base)}/store/tags">'
            f'<input type="text" name="q" value="{esc(wanted)}" maxlength="{TAG_MAX}" aria-label="Letters a tag holds" '
            'placeholder="letters a tag holds"><button type="submit">Show</button></form>',
            f"<p>{counted(len(tags), 'tag')} " + (f"{'holds' if one else 'hold'} “{esc(wanted)}”" if wanted
                                                  else f"{'is' if one else 'are'} in use")
            + (". It" if one else ", the most used first. Each") + " opens every record and journal entry that "
            "carries it.</p>"]
    body.append(_tag_table(shown, base) if shown else '<p class="dim">No tag matches.</p>')
    if page * TAGS_PAGE_LIMIT < len(tags):
        query = {name: value for name, value in (("q", wanted),) if value}
        query["page"] = str(page + 1)
        body.append(f'<p><a href="{esc(base)}/store/tags?{esc(urllib.parse.urlencode(query))}">More</a></p>')
    return _shell("Tags", base, body, tab="tags")


def tag_page(store: Store, params: Mapping[str, Sequence[str]], *, base: str) -> str:
    """GET /store/tag?name=<tag>: every record and journal entry that carries exactly that tag, newest first."""
    name = _one(params, "name").strip()
    if not name:
        raise ViewerError("name must be a tag")
    if len(name) > TAG_MAX or any(ord(ch) < 32 or ord(ch) == 127 for ch in name):
        raise ViewerError(f"a tag is {TAG_MAX} characters at most and holds no line break")
    page = _number(params, "page", 1, 10_000)
    paint = store.subject_colors()                  # only after every check: a refused request reads nothing more
    rows, total = store.tagged(name, limit=TAG_PAGE_LIMIT, offset=(page - 1) * TAG_PAGE_LIMIT)
    body = [f'<p>{_entries(total)} {"carries" if total == 1 else "carry"} the tag <span class="tag">{esc(name)}</span>'
            ", newest first. "
            f'<a href="{esc(base)}/store/tags">Every tag</a></p>']
    if rows:
        body.append(_table(("entry", "kind", "project", "written", "text", "tags"), [
            (_entry_link(base, row["id"]), esc(f'{row["table"]}: {row["kind"]}'),
             _project_link(base, str(row.get("subject") or ""), paint), esc(_when(row.get("created_at"))),
             esc(_short(row.get("text"), 200)), _tags(row.get("tags"))) for row in rows], words=(2, 4, 5)))
    else:
        body.append('<p class="dim">No entry carries it.</p>')
    if page * TAG_PAGE_LIMIT < total:
        query = urllib.parse.urlencode({"name": name, "page": str(page + 1)})
        body.append(f'<p><a href="{esc(base)}/store/tag?{esc(query)}">Older</a></p>')
    return _shell(f"Tag: {name}", base, body)


# ---------------------------------------------------------------------- search


def search_page(store: Store, engine: Any, params: Mapping[str, Sequence[str]], *, base: str) -> str:
    """GET /store/search: memory_search's ranking, with explain on."""
    query = _one(params, "q").strip()
    if len(query) > QUERY_MAX:
        raise ViewerError(f"q is longer than {QUERY_MAX} characters")
    project = _one(params, "project").strip().lower()
    if project and not _WORD.fullmatch(project):
        raise ViewerError("project must be a project's name: letters, digits, dots, dashes and underscores")
    kinds = tuple(dict.fromkeys(k.strip().lower() for k in params.get("kind") or [] if k.strip()))
    unknown = [k for k in kinds if k not in RECORD_KINDS + JOURNAL_KINDS]
    if unknown:
        raise ViewerError(f"kind must be one of {', '.join(RECORD_KINDS + JOURNAL_KINDS)}")
    full_form = bool(_one(params, "form"))          # the page's own form, whose unticked boxes send nothing
    journal = _switch(params, "journal", not full_form or bool(_one(params, "journal")))
    turns = _switch(params, "turns", False)
    dormant = _switch(params, "dormant", False)
    pinned = _switch(params, "pinned", False)
    limit = _number(params, "limit", SEARCH_LIMIT, SEARCH_MAX)

    boxes = "".join(
        f'<label><input type="checkbox" name="kind" value="{esc(k)}"{" checked" if k in kinds else ""}> {esc(k)}</label>'
        for k in RECORD_KINDS + JOURNAL_KINDS)
    body = [f'<form class="search" method="get" action="{esc(base)}/store/search">'
            '<input type="hidden" name="form" value="1">'
            f'<input type="search" name="q" value="{esc(query)}" maxlength="{QUERY_MAX}" aria-label="Words to find">'
            f'<input type="text" name="project" value="{esc(project)}" maxlength="60" '
            'aria-label="Only this project" placeholder="any project">'
            f'<label><input type="checkbox" name="journal" value="1"{" checked" if journal else ""}> journal entries</label>'
            f'<label><input type="checkbox" name="turns" value="1"{" checked" if turns else ""}> conversation copies</label>'
            f'<label><input type="checkbox" name="dormant" value="1"{" checked" if dormant else ""}> dormant records</label>'
            f'<label><input type="checkbox" name="pinned" value="1"{" checked" if pinned else ""}> pinned only</label>'
            f"{boxes}"
            '<button type="submit">Search</button></form>']
    if not query:
        body.append('<p class="dim">Search ranks entries as memory_search does, and shows what scored each one.</p>')
        return _shell("Search the store", base, body, here="search", heading=SEARCH_HEADING)
    if _ENTRY_ID.fullmatch(query):
        body.append(f"<p>That is an entry's id: {_entry_link(base, query)}.</p>")

    paint = store.subject_colors()                  # only for a search: every check is past, and the form shows none
    filters = Filters(kinds=kinds, subject=project or None, include_journal=journal, include_turns=turns,
                      include_dormant=dormant, pinned=pinned)
    hits = engine.search(query, filters, limit, explain=True)
    if not hits:
        subjects, tags = engine.nearest(query)
        body.append("<p>No hits.</p>")
        if subjects:
            body.append("<p>Nearest projects: " + ", ".join(f"{_project_chip(base, s, paint)} ({n:,})"
                                                            for s, n in subjects) + "</p>")
        if tags:
            body.append("<p>Nearest tags: " + ", ".join(f"{esc(t)} ({n:,})" for t, n in tags) + "</p>")
        return _shell(f"Search: {query}", base, body, here="search", heading=SEARCH_HEADING)

    items = []
    for hit in hits:
        row = hit.row
        if hit.table == "turn":
            name = esc(hit.id)
            what = "conversation copy"
            text = f'prompt: {row.get("prompt") or ""} reply: {row.get("reply") or ""}'
            project_cell = ""
        else:
            name = _entry_link(base, hit.id)
            what = f'{"record" if hit.table == "record" else "journal"}: {row.get("kind")}'
            if row.get("source"):
                what += f', {row["source"]}'
            if is_auto(row):
                what += ", auto"
            if hit.table == "record" and dormant and is_dormant("record", row, utcnow()):
                what += ", dormant"
            if row.get("model"):
                what += f', {model_phrase(row)}'
            text = row.get("text")
            if hit.span is not None:                        # scored by its best passage: that one is shown
                n, of = hit.passage or (0, 0)
                what += f", passage {n} of {of}"
                text = str(text or "")[hit.span[0]:hit.span[1]].strip()
            project_cell = f" in {_project_chip(base, str(row.get('subject') or ''), paint)}"
        lines = [f"<strong>{name}</strong> {esc(what)}{project_cell}, {esc(_when(row.get('created_at')))}, "
                 f'score {hit.score:.3f}', f"<div>{esc(_short(text, 500))}</div>"]
        if hit.table != "turn":
            live = [link for link in store.links_for(hit.id)
                    if not link.get("reversed_at") and link["kind"] != "related"]
            if live:
                lines.append('<div class="dim">links: ' + "; ".join(
                    f'{esc(_LINK_WORDS[link["kind"]][0 if link["direction"] == "from" else 1])} '
                    f'{_entry_link(base, link["other"])}' for link in live) + "</div>")
        if hit.why:
            lines.append(f"<pre>{esc(hit.why)}</pre>")
        items.append("<li>" + "".join(lines) + "</li>")
    body.append(f"<p>{counted(len(hits), 'hit')}, best first.</p>")
    body.append('<ol class="hits">' + "".join(items) + "</ol>")
    return _shell(f"Search: {query}", base, body, here="search", heading=SEARCH_HEADING)
