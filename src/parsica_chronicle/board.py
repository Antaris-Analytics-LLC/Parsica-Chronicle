"""The bulletin board: the user's open decisions, tasks, projects and posts, pinned at the top of the journal and of
every session's opening, so no session has to remember to look for them.

An item has an id the server makes from its type and a number (d-1, t-1, p-1, and b-1 for a post, b for bulletin),
never reused, since nothing is deleted; a name, its title; a status from its type's list; a brief description; the
project it belongs to; and links, each one of LINK_KINDS with a title and an address. Once an item is made only its
status changes (store layout 19): everything else stays as it was written. A closed item (a decision
settled or superseded, a task done, a project done or retired, a post closed) leaves the board and stays on record;
setting an open status again brings it back. Posted, on the board, is every item not closed.

Who changes it: any session, through board_write, and only with the user's own words quoted, the ones that ask for
the change. Every change is a row on record with the quote, the session, its surface and the model that wrote it,
with how that is known (provenance, store.py). The server checks what it can: where it keeps the session's own
prompts (the conversation copies of a Claude Code or Codex session), it looks for the quote among them and records
whether it was found. Nothing is refused because it was not. There is no form on any page: board text reaches every
session's opening, and a form would let in words the user never gave a session.

Reserved tags on journal entries (journal_write): item:<id>, type:<type> and status:<status>. The server checks each;
one that names no board item, no type, or no status of that type is left off, and the reply says why and what is
allowed. The entry is written either way. journal_read takes tag, so item:t-3 reads an item's record: its changes
and the entries filed under it.

Search is unchanged: a status labels an item and moves nothing in memory_search.
"""

from __future__ import annotations

import re
from typing import Any, Iterable, Mapping, Sequence

TYPES = ("decision", "task", "project", "post")
# Each type's status words. Notes take the post's six.
STATUSES: dict[str, tuple[str, ...]] = {
    "decision": ("open", "in progress", "settled", "superseded"),
    "task": ("open", "in progress", "blocked", "done"),
    "project": ("active", "paused", "done", "retired"),
    "post": ("open", "in progress", "on hold", "seen", "answered", "closed"),
}
CLOSED: dict[str, tuple[str, ...]] = {"decision": ("settled", "superseded"), "task": ("done",),
                                      "project": ("done", "retired"), "post": ("closed",)}
PREFIX = {"decision": "d", "task": "t", "project": "p", "post": "b"}
ITEM_ID = re.compile(r"[dtpb]-[1-9][0-9]{0,6}")
# What an item's link points at; PR is kept as pr.
LINK_KINDS = ("document", "repo", "pr", "page", "issue", "commit", "branch", "file", "release", "site", "dataset",
              "entry", "record", "item", "session", "chat", "meeting", "other")
LINKS_MOST = 8
LINK_TITLE_MAX = 80
LINK_ADDRESS_MAX = 300
# The words a decision stored as interim moves to in progress with, at the move to store layout 19: the user's own.
INTERIM_QUOTE = "in progress is the most obvious one for sure"
NAME_MAX = 80
DESCRIPTION_MAX = 160
QUOTE_MAX = 500
OPENING_MOST = 8          # items a Claude Code opening lists, by name alone; the count of the rest follows
RESERVED = ("item", "type", "status")


def status_word(raw: Any) -> str:
    """A status as the board keeps it: lowercase, with a dash or an underscore read as a space."""
    return re.sub(r"\s+", " ", re.sub(r"[-_]", " ", str(raw or ""))).strip().lower()


def first_status(item_type: str) -> str:
    return STATUSES[item_type][0]


def is_closed(item_type: str, status: str) -> bool:
    return status in CLOSED.get(item_type, ())


def allowed(item_type: str) -> str:
    return ", ".join(STATUSES[item_type])


def link_kind(raw: Any) -> str:
    """A link's kind as the board keeps it: lowercase, so PR is pr."""
    return str(raw or "").strip().lower()


def link_text(link: Mapping[str, Any]) -> str:
    """One link as it reads: its kind (PR in capitals), its title, and its address."""
    kind = "PR" if link["kind"] == "pr" else link["kind"]
    return f"{kind} {link['title']}: {link['address']}"


# ---------------------------------------------------------------------- how it reads

BOARD_TITLE = "Board: open decisions, tasks, projects and posts"
BOARD_HINT = ("board_write changes it, quoting the user's own words; journal_read with tag item:<id> reads an "
              "item's record.")


def line(item: Mapping[str, Any], *, brief: bool = False) -> str:
    """One item on one line: id, type, status, project, name and, unless *brief*, its description and links."""
    head = f"{item['id']}  {item['type']}, {item['status']}"
    if item.get("subject"):
        head += f" ({item['subject']})"
    text = f"{head}: {item['name']}"
    if not brief and item.get("description"):
        text += f". {item['description']}"
    if not brief and item.get("links"):
        text += ". Links: " + "; ".join(link_text(link) for link in item["links"])
    return text


def title(items: Sequence[Mapping[str, Any]]) -> str:
    return f"{BOARD_TITLE} ({len(items)} open)"


def opening_lines(items: Sequence[Mapping[str, Any]]) -> str:
    """The board in a Claude Code opening, where room is short: each item by name, OPENING_MOST at most."""
    if not items:
        return f"{BOARD_TITLE}: none open."
    shown = [line(item, brief=True) for item in items[:OPENING_MOST]]
    rest = len(items) - len(shown)
    tail = [f"{rest} more on the board: journal_read."] if rest > 0 else []
    return "\n".join([title(items)] + ["  " + text for text in shown] + tail)


def change_line(change: Mapping[str, Any]) -> str:
    """One change on an item's record: when, what, by whom, and the user's words with what the server found."""
    what = change["what"]
    if what == "added":
        did = f"added as {change.get('after')}"
    else:
        did = f"{what}: {change.get('before') or 'none'} to {change.get('after') or 'none'}"
    who = ", ".join(str(change[k]) for k in ("session", "surface") if change.get(k)) or "no session"
    if change.get("model"):
        how = "per its client" if change.get("model_from") == "client" else "by its own word"
        who += f", {change['model']} {how}"
    found = change.get("quote_found")
    check = ("found in the session's own prompts" if found == 1 else
             "not found in the session's own prompts" if found == 0 else
             "this session keeps no prompts to check it against" if change.get("session") else
             "no session's prompts to check it against")
    return (f"{str(change.get('at') or '')[:16].replace('T', ' ')} UTC  {did} ({who}). "
            f"Quoted: \"{change['quote']}\" ({check})")


# ---------------------------------------------------------------------- reserved tags

def check_tags(tags: Iterable[str], items: Mapping[str, Mapping[str, Any]]) -> tuple[list[str], list[str]]:
    """The tags a journal entry keeps, and a line for each reserved one left off with why. *items* holds the board
    items the tags name, by id. A status is held to the type its item or its type tag gives, else to any type."""
    kept: list[str] = []
    dropped: list[str] = []
    tags = list(tags)
    named_type = None
    for tag in tags:
        prefix, _, value = tag.partition(":")
        if prefix == "item" and value in items:
            named_type = items[value]["type"]
        elif prefix == "type" and value in TYPES and named_type is None:
            named_type = value
    for tag in tags:
        prefix, sep, value = tag.partition(":")
        if not sep or prefix not in RESERVED:
            kept.append(tag)
            continue
        if prefix == "item":
            if value in items:
                kept.append(tag)
            else:
                dropped.append(f"{tag}: no board item has that id")
        elif prefix == "type":
            if value in TYPES:
                kept.append(tag)
            else:
                dropped.append(f"{tag}: a type is one of {', '.join(TYPES)}")
        else:
            word = status_word(value)
            types = (named_type,) if named_type else TYPES
            if any(word in STATUSES[t] for t in types):
                kept.append(f"status:{word}")
            else:
                choices = allowed(named_type) if named_type else "; ".join(f"{t}: {allowed(t)}" for t in TYPES)
                dropped.append(f"{tag}: a status is one of {choices}")
    return kept, dropped


def first_subject(tags: Iterable[str]) -> str | None:
    """The tag that names an entry's subject when it was given none: the first that is not a reserved one."""
    return next((t for t in tags if t.partition(":")[0] not in RESERVED or ":" not in t), None)


def quote_held(quote: str, prompts: Sequence[str]) -> bool:
    """Whether *quote* is in one of *prompts*, read alike: case, runs of spaces and curly quotes set aside."""
    def plain(text: str) -> str:
        text = text.replace("’", "'").replace("‘", "'").replace("“", '"').replace("”", '"')
        return re.sub(r"\s+", " ", text).strip().casefold()
    wanted = plain(quote).strip("\"' ")
    return bool(wanted) and any(wanted in plain(prompt) for prompt in prompts)
