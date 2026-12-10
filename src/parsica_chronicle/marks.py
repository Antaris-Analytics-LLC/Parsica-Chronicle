"""Not keeping a turn: marks a person types into a prompt so that the conversation copies keep nothing
of it.

- #nokeep anywhere in a prompt marks that turn: neither its prompt nor its reply is stored, and nothing from it
  reaches a checkpoint or a record. Its number and time stay, so the session's turns still count in order.
- #no-session anywhere in a prompt marks the whole session: every turn of it, the ones already stored included,
  live or archived, and every turn after. The text already stored is removed so that it leaves no trace in the
  store's file (store.py, the scrub). #nokeep-session, the name first proposed, does the same.

A mark is read only in what the person types, the prompt; a reply that quotes it marks nothing. It is read the
way a person writes it: any case, at the start of a line, after a space or a bracket, before a full stop. A
longer word that only starts with it (#nokeeper) is not a mark, so it is never taken by accident.

What a mark does not touch: what was written from a session's earlier turns before the mark (its checkpoints and
records are durable memory and stay in the store: Chronicle deletes neither, and the store viewer's pages only
read), the backups made before, and the fingerprints Codex's bookkeeping keeps of each message so that a repeat is
never stored twice (a fingerprint is a one-way hash: it is not the text and the text cannot be read back from it).
"""

from __future__ import annotations

import re

TURN_MARK = "#nokeep"
SESSION_MARK = "#no-session"
SESSION_ALIAS = "#nokeep-session"

_BEFORE = r"(?<![\w#-])"          # not inside a longer word, a hashtag or a hyphenated name
_TURN = re.compile(_BEFORE + r"#nokeep(?![\w])", re.IGNORECASE)            # #nokeep-session counts as a turn mark too
_SESSION = re.compile(_BEFORE + r"#(?:no-session|nokeep-session)(?![\w-])", re.IGNORECASE)

# What the models see in place of a marked turn, in a checkpoint's or an ingest's stretch.
PLACEHOLDER = "Marked by the user not to keep. Its text is not here; write nothing about it."


def session_marked(prompt: str | None) -> bool:
    """Whether *prompt* marks its whole session not to keep."""
    return bool(prompt) and _SESSION.search(prompt) is not None


def turn_marked(prompt: str | None) -> bool:
    """Whether *prompt* marks its turn not to keep: a turn mark, or a session mark, which covers the turn too."""
    return bool(prompt) and (_TURN.search(prompt) is not None or session_marked(prompt))
