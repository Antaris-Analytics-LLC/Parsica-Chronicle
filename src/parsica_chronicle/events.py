"""What the service takes for a Codex event (hooks.py), made from Codex's own hook JSON. On Python's standard library
alone, so that a hook can load it in a moment (quick.py); bridge.py hands these on as its own.

The event keeps the fields the service reads, adds the session's subject (its folder's name, as for Claude Code) and
an event id that is the digest of the rest, so that an event sent twice is stored once. A session's start and end
also carry the time the hook saw them, so that each is its own: a resume, or an end after it, can match an earlier
one word for word.
"""

from __future__ import annotations

import hashlib
import json
import re
import time
from typing import Any

# A Codex event as the service takes one (hooks.py): its subject's letters, and the field each turn event carries. A
# session whose folder gives no subject is sent with none (codex_subject).
CODEX_SUBJECT = re.compile(r"[a-z0-9][a-z0-9._-]{0,59}")
CODEX_TEXT = {"UserPromptSubmit": "prompt", "Stop": "last_assistant_message"}


def codex_subject(cwd: Any) -> str | None:
    """A Codex session's subject: its folder's name, lowercased, as a Claude Code session's is, in the letters the
    service takes for a Codex subject (anything else becomes a dash). A folder that gives none, such as a cloud
    session's /workspace above its several repositories, gives None: the session has no project, as a Claude Code
    session there has none, until memory_open gives it one. No label is given automatically, so that one can be
    given later."""
    text = str(cwd or "").strip()
    folder = "" if text.rstrip("/") == "/workspace" else ([p for p in re.split(r"[\\/]+", text) if p] or [""])[-1]
    subject = re.sub(r"[^a-z0-9._-]+", "-", folder.lower()).lstrip("._-")[:60]
    return subject if CODEX_SUBJECT.fullmatch(subject) else None


def now() -> str:
    """This computer's time in UTC, written as the service writes its times: when the hook saw an event."""
    seconds, nanoseconds = divmod(time.time_ns(), 1_000_000_000)
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(seconds)) + f".{nanoseconds // 1000:06d}Z"


def codex_event(raw: dict[str, Any]) -> dict[str, Any]:
    """Codex's own hook JSON as the service takes a Codex event: the fields it reads, the session's subject, and an
    event id that is the digest of the rest. The same event sent twice has the same id and is stored once; two
    turns with the same words have different turn ids, and so different event ids.

    A session's start or resume and its end carry, as at, the time the hook saw them, and the id covers it. A session
    that is resumed, ends and is resumed again can do so in the same words as before, and its second resume and end
    are their own, not the first ones sent again. The outbox sends the event it kept, at and all, so an event sent
    again from there is still stored once.

    The model Codex names goes with every event that carries one, since the service keeps it on the session and on
    the turn (hooks._note_client_model): it is a field the service reads, so the id covers it. An event that names
    none is as it was before the model was sent, id and all."""
    name = raw.get("hook_event_name")
    event: dict[str, Any] = {"session_id": raw.get("session_id"), "hook_event_name": name,
                             "subject": codex_subject(raw.get("cwd")), "cwd": raw.get("cwd")}
    if name in CODEX_TEXT:
        event["turn_id"] = raw.get("turn_id")
        event[CODEX_TEXT[name]] = raw.get(CODEX_TEXT[name])
    elif raw.get("turn_id") is not None:
        event["turn_id"] = raw.get("turn_id")
    if name == "SessionStart":
        event["source"] = raw.get("source", "startup")
    if name in ("SessionEnd", "Interrupt"):
        event["reason"] = raw.get("reason", "interrupted" if name == "Interrupt" else "session_end")
    if name in ("SessionStart", "SessionEnd"):
        event["at"] = now()
    model = raw.get("model")
    if isinstance(model, str) and model.strip():
        event["model"] = model              # as Codex gave it: the service holds it to a model's name, not this
    canonical = json.dumps(event, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    event["event_id"] = hashlib.sha256(canonical).hexdigest()
    return event
