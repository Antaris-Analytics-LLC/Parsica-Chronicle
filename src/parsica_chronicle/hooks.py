"""The Claude Code hooks: three routes that mirror a session into the store.

    POST /hooks/start   SessionStart   registers the session, replies with the journal as context
    POST /hooks/turn    UserPromptSubmit stores the prompt; Stop stores the reply and closes the turn
    POST /hooks/end     SessionEnd     queues the final checkpoint

Claude Code's own session_id is the Chronicle session id, so the mirror and the
model's tool calls land on one session. The subject is the repository folder
name from cwd; a cloud session with several repositories starts in /workspace,
above its clones, and gets none. Every route answers before any work; the work
the hooks trigger (checkpoints, ingest) is queued as jobs for the worker. A
field the docs did not confirm is tolerated: an unknown shape is logged, never
refused. A hook delivered twice (from two settings files at once, or a
retry) stores nothing the second time: a repeated prompt is not appended, and a
repeated reply closes no second turn and queues no second checkpoint.

Jobs are queued only with the background work on (the caller passes background,
from CHRONICLE_PROVIDER). With it off the hooks mirror and nothing else: each
closed turn is settled (store.settle_checkpoints), so no checkpoint is owed for
it, and a worker switched on later starts with the turns that come after.

The mirror has a switch of its own (the caller passes copies, from
CHRONICLE_CONVERSATION_COPIES; on by default). With it off the turn route keeps
no prompt and no reply, counts no turn and queues no job, on either surface.
The start route still registers the session and replies with the journal, and
the end route still ends the session.

Both stored fields pass the credential gate, raw and as stored. A credential in
session_id refuses the hook (400, nothing stored), since the id is the key; a
credential in the folder name drops the subject, and the session is stored
without one. The 400 and the log name the field, never the value.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import threading
import time
from datetime import timedelta
from typing import Any, Mapping

from . import board
from .config import DEFAULT_STRETCH_CHARS
from .gates import first_credential
from .mirror import CHECKPOINT_EVERY, queue_stretch, stretches_for
from .render import FOCUS_LINE, Budget, failure_line, journal_block, narrowed, pins_section, shown_whole
from .store import Store, StoreError, iso, model_name, short_id, utcnow, visible

log = logging.getLogger("parsica_chronicle.hooks")

START_BUDGET = 9500        # the opening's ceiling, a hard one: past 10,000 characters Claude Code saves an opening
                            # to a file and shows the session 2 KB of it
PINS_START_ROOM = 5500      # how much of it the pins may take, so that 4,000 are left for the rest: past it their
                            # lines are shortened evenly (render.pins_section)
HANDOFF_CHARS = 1200        # the latest handoff's text in the opening; a longer one is cut there, with where to read it
PREVIEW_CHARS = 160         # every other entry in the opening: its first words, with where to read it
SECTION_MOST = 3            # entries a section of the opening shows, at most
START_CUT = "The opening stops here to stay short; journal_read and memory_open have the rest."
CLOUD_ROOT = "/workspace"   # where a cloud session with several repositories starts, above its clones
_CODEX_TURN_ID = r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}"      # a Codex turn's own id
_CODEX_TEXT = {"UserPromptSubmit": "prompt", "Stop": "last_assistant_message"}   # the field each event carries
# Two sets of hooks for one session start (a client's own Chronicle plugin and the hooks setup wrote, or a plugin
# loaded for one session beside them) start together, and each ends within bridge.START_SECONDS of its own start, 25
# seconds, so they reach the service within that of each other. Within this many seconds, a second start of the same
# session and the same kind, with no end between, is the same start: it gets an empty opening (_first_opening).
ONE_OPENING_SECONDS = 30
_clock = time.monotonic                 # tests move it
_opened: dict[tuple[str, str, str], float] = {}     # (store, session, kind of start): when it was given the journal
_opened_lock = threading.Lock()


class HookError(Exception):
    """The hook payload cannot be used; the route answers 400 with this message."""


def _codex_string(store: Store, payload: Mapping[str, Any], field: str, pattern: str) -> str:
    raw = payload.get(field)
    if first_credential([(field, raw)], store.secrets):
        raise HookError(f"refused: the {field} field contains a credential")
    if not isinstance(raw, str) or re.fullmatch(pattern, raw) is None:
        raise HookError(f"invalid or missing {field}")
    return raw


def _codex_fields(store: Store, payload: Mapping[str, Any]) -> tuple[str, str | None, str]:
    """A Codex event's session, subject and event id, each checked. A session whose folder gives no subject (a cloud
    /workspace) is sent with none, as null or left out (bridge.codex_subject): it has no project, as a Claude Code
    session there has none, until memory_open gives it one."""
    session = _codex_string(store, payload, "session_id", r"[A-Za-z0-9][A-Za-z0-9._:-]{0,79}")
    subject = None
    if payload.get("subject") is not None:
        subject = _codex_string(store, payload, "subject", r"[a-z0-9][a-z0-9._-]{0,59}")
    event_id = _codex_string(store, payload, "event_id", r"[0-9a-f]{64}")
    return session, subject, event_id


def _codex_digest(payload: Mapping[str, Any]) -> str:
    try:
        encoded = json.dumps({k: v for k, v in payload.items() if k != "event_id"},
                             sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    except (TypeError, ValueError, UnicodeError):
        raise HookError("invalid hook payload") from None
    return hashlib.sha256(encoded).hexdigest()


def _codex_lifecycle(store: Store, payload: Mapping[str, Any], event: str, *, older: bool = False) -> dict[str, Any]:
    if payload.get("hook_event_name") != event:
        raise HookError("invalid hook_event_name")
    session, subject, event_id = _codex_fields(store, payload)
    turn_id = ""
    if payload.get("turn_id") is not None:
        turn_id = _codex_string(store, payload, "turn_id", _CODEX_TURN_ID)
    try:
        return store.record_codex_lifecycle(session, subject, event_id, event, _codex_digest(payload), turn_id,
                                            older=older)
    except StoreError as exc:
        raise HookError(str(exc)) from None


def _codex_checkpoints(store: Store, session_id: str, background: bool, stretch_chars: int) -> None:
    """Queue the checkpoints a Codex session's closed turns are due, each with its ingest, or settle them with the
    background work off. A stretch closes at CHECKPOINT_EVERY turns or *stretch_chars* of clipped text."""
    if background:
        store.queue_codex_checkpoints(session_id, CHECKPOINT_EVERY, limit=stretch_chars)
    else:
        store.settle_checkpoints(session_id)


def _folder_name(cwd: str | None) -> str | None:
    """The last part of a Unix or Windows path, as it came."""
    if not cwd:
        return None
    parts = [p for p in re.split(r"[\\/]+", str(cwd).strip()) if p]
    return parts[-1] if parts else None


def _is_cloud_root(cwd: str | None) -> bool:
    return bool(cwd) and str(cwd).strip().rstrip("/") == CLOUD_ROOT


def subject_from_cwd(cwd: str | None) -> str | None:
    """The repository folder name, lowercased, from a Unix or Windows path; None for the cloud root."""
    if _is_cloud_root(cwd):
        return None
    folder = _folder_name(cwd)
    return folder.lower() if folder else None


def _session_id(store: Store, payload: Mapping[str, Any]) -> str:
    raw = payload.get("session_id")
    session_id = str(raw or "").strip()
    found = first_credential([("session_id", [raw, session_id])], store.secrets)
    if found:
        log.warning("hook refused: the session_id field contains what looks like %s; nothing was stored", found[1])
        raise HookError(f"refused: the session_id field contains what looks like {found[1]}; nothing was stored")
    if not session_id or len(session_id) > 80:
        raise HookError("session_id is missing")
    return session_id


def _subject(store: Store, payload: Mapping[str, Any]) -> str | None:
    """The folder-name subject; None for the cloud root (several repositories, no one subject) or when the
    name carries a credential: the session is stored without one."""
    if _is_cloud_root(payload.get("cwd")):
        return None
    folder = _folder_name(payload.get("cwd"))
    subject = folder.lower() if folder else None
    found = first_credential([("subject", [folder, subject])], store.secrets)
    if found:
        log.warning("the subject field (the folder name) contains what looks like %s; "
                    "the session is stored without a subject", found[1])
        return None
    return subject


def _event_name(payload: Mapping[str, Any]) -> str:
    """The hook_event_name a payload gave, as a log line names it: made visible, one line, or ? when it gave
    none."""
    return visible(str(payload.get("hook_event_name", "?")))


def _keys(payload: Mapping[str, Any]) -> str:
    """The keys a payload gave, as a log line lists them: sorted, each made visible, one line."""
    return ", ".join(visible(str(key)) for key in sorted(payload, key=str))


def _client_model(store: Store, payload: Mapping[str, Any]) -> str | None:
    """The model the client names in the payload (Claude Code at SessionStart; Codex with every event but
    SessionEnd), when it is a model's name and not a credential; else None, and nothing of it is stored."""
    raw = payload.get("model")
    name = model_name(raw)
    if name is None:
        if raw is not None:
            log.info("a %s hook named a model that is not a model's name; not stored", _event_name(payload))
        return None
    if first_credential([("model", [raw, name])], store.secrets):
        log.warning("the model field of a %s hook looks like a credential; not stored", _event_name(payload))
        return None
    return name


def _note_client_model(store: Store, session_id: str, payload: Mapping[str, Any], turn: int | None = None) -> None:
    """Keep the model the client named: on the session, and on the turn when one was stored with it. A turn keeps
    the model that came with its reply, the one that answered, whichever of its two messages arrives first. A
    prompt that arrives after its turn's reply is an older message: it does not replace the model on the turn, and
    it does not move the session's model back to its own; it gives the session a model only when none is known."""
    model = _client_model(store, payload)
    if model is None:
        return
    in_order = True
    if turn:
        in_order = store.set_turn_model(session_id, turn, model,
                                        answers=payload.get("hook_event_name") != "UserPromptSubmit")
    if in_order or not (store.get_session(session_id) or {}).get("model"):
        store.set_session_model(session_id, model, "client")


def _ensure_session(store: Store, payload: Mapping[str, Any]) -> dict[str, Any]:
    session_id = _session_id(store, payload)
    session = store.get_session(session_id)
    if session is not None and session.get("surface") == "codex":
        raise HookError("Codex sessions require the Codex hook surface")
    if session is None:
        session = store.register_session(session_id, "code", subject=_subject(store, payload))
        log.info("session %s registered by a %s hook", short_id(session_id), _event_name(payload))
    return session


# ---------------------------------------------------------------------- start

def start_context(store: Store, session: Mapping[str, Any]) -> str:
    """What a Claude Code session reads before its first prompt: facts, not instructions, in START_BUDGET
    characters at most. The failure line comes first while any job has failed and is not cleared; then the board;
    then every pin, one line each (render.pins_section), whatever the session's project; then the latest
    handoff, cut at HANDOFF_CHARS; then up to
    three of each other kind, each cut at PREVIEW_CHARS with the memory_search call that returns it
    whole: notes for the session, recent checkpoints, and last the other subjects'
    handoffs. What does not fit is left out, and the last line says where the rest is. A pin is never among
    what is left out while any pin's line still holds text."""
    now = utcnow()
    subject = session.get("subject") or None
    # Focus mode (render.narrowed), off unless the session turned it on: then it keeps to its project, with every pin
    # and the notes addressed to it by its id; one with no project keeps to none at all, every pin and nothing else.
    scoped = narrowed(session)
    budget = Budget(START_BUDGET - len(START_CUT) - 2, hard=True)
    client = "Codex" if session.get("surface") == "codex" else "Claude Code"
    head = (f"Chronicle session for this {client} session: {session['id']}"
            + (f", subject {subject}" if subject else ", no subject")
            + f". Chronicle tool calls take session=\"{session['id']}\". The shared journal follows.")
    line = failure_line(store, now)      # first, while any job has failed and is not cleared
    if line:
        budget.add(line, force=True)
    budget.add(head, force=True)
    if scoped and subject:
        budget.add(FOCUS_LINE.format(subject=subject), force=True)
    items = [] if scoped and not subject else store.board_items(subject=subject if scoped else None)
    if items:                            # the bulletin board, pinned: each open item by name (board.py)
        budget.add(board.opening_lines(items))
    # Every pin, one line each, before anything that can be left out for want of room, and whatever the session's
    # project: a pin is an instruction for every session, narrowed or not.
    pins = [pin for pin in store.pins_now() if not pin.get("superseded_by")]
    if pins:                             # at most PINS_START_ROOM of the START_BUDGET, in that proportion
        room = min(PINS_START_ROOM, START_BUDGET * PINS_START_ROOM // 9500, budget.left - 2)
        budget.add(pins_section(pins, max(0, room)))

    def preview(entry: Mapping[str, Any], cut_at: int = PREVIEW_CHARS) -> str:
        return journal_block(entry, now=now, cut_at=cut_at, show_tags=False)

    others: list[dict[str, Any]] = []
    if subject:
        own = store.journal_latest_handoff(subject)
        budget.section(f"Latest handoff for {subject}", [preview(own, HANDOFF_CHARS)] if own else [],
                       empty=f"none for {subject} yet.")
        if not scoped:
            others = store.journal_latest_handoffs_by_subject(limit=3, exclude_subject=subject)
    elif not scoped:
        handoffs = store.journal_latest_handoffs_by_subject(limit=4)
        blocks = [preview(handoffs[0], HANDOFF_CHARS)] + [preview(h) for h in handoffs[1:]] if handoffs else []
        budget.section("Latest handoffs, one per subject, newest first", blocks, empty="none yet.",
                       more_hint="journal_read", most=SECTION_MOST)

    notes = (store.journal_notes_for(session, iso(now - timedelta(hours=48)), limit=6,
                                     subject=subject if scoped else None) if subject or not scoped else [])
    budget.section("Notes for this session", [preview(n) for n in notes], more_hint="journal_read",
                   most=SECTION_MOST)
    # Seen is for a note put whole into the opening. One cut at PREVIEW_CHARS was shown in part: nothing is stamped
    # for it, and memory_open or journal_read, which give it whole, stamp it then.
    store.stamp_seen(shown_whole(notes, budget, cut_at=PREVIEW_CHARS), session)

    checkpoints = store.journal_entries(kinds=["checkpoint"], subject=subject, limit=4) if subject else []
    if len(checkpoints) < 4 and not scoped:
        seen = {c["id"] for c in checkpoints}
        checkpoints += [c for c in store.journal_entries(kinds=["checkpoint"], limit=6) if c["id"] not in seen][: 4 - len(checkpoints)]
    budget.section("Recent checkpoints", [preview(c) for c in checkpoints], empty="none yet.", more_hint="journal_read",
                   most=SECTION_MOST)

    if others:
        budget.section("Latest handoffs on other subjects", [preview(h) for h in others], most=SECTION_MOST)
    text = budget.render()
    return text + "\n\n" + START_CUT if budget.trimmed else text


def _first_opening(store: Store, session_id: str, source: str) -> bool:
    """Whether a session start gets the journal: no start of the same session and the same kind (startup, resume,
    clear, compact, fork) was given it within ONE_OPENING_SECONDS, with no end of the session between. A second is
    a second set of hooks for the same start, and the session reads the journal once. Kept in this process alone:
    nothing of it is stored, and a restart forgets it."""
    now = _clock()
    key = (str(store.db_path), session_id, source)
    with _opened_lock:
        for old in [k for k, at in _opened.items() if now - at >= ONE_OPENING_SECONDS]:
            del _opened[old]
        if key in _opened:
            return False
        _opened[key] = now
        return True


def _forget_openings(store: Store, session_id: str, source: str | None = None) -> None:
    """A session's ended, or one of its openings could not be made: its next start gets the journal."""
    with _opened_lock:
        for key in [k for k in _opened if k[:2] == (str(store.db_path), session_id) and source in (None, k[2])]:
            del _opened[key]


def _opening(store: Store, session: Mapping[str, Any], source: str) -> str:
    """The journal for a session start (start_context), or "" when the session was given it for this same start
    a moment ago (_first_opening)."""
    if not _first_opening(store, session["id"], source):
        log.info("session %s start (%s) answered with an empty opening: it read the journal a moment ago",
                 short_id(session["id"]), visible(source))
        return ""
    try:
        context = start_context(store, session)
    except Exception:
        _forget_openings(store, session["id"], source)
        raise
    store.mark_session_read(session["id"])
    return context


def hook_start(store: Store, payload: Mapping[str, Any], *, surface: str = "code") -> dict[str, Any]:
    source = str(payload.get("source") or "startup")
    if surface == "codex":
        receipt = _codex_lifecycle(store, payload, "SessionStart")
        _note_client_model(store, receipt["session"], payload)
        context = _opening(store, store.get_session(receipt["session"]), source)
        return {**receipt, "hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": context}}
    session_id = _session_id(store, payload)
    existing = store.get_session(session_id)
    if existing is not None and existing.get("surface") == "codex":
        raise HookError("Codex sessions require the Codex hook surface")
    session = store.register_session(session_id, "code", subject=_subject(store, payload))
    _note_client_model(store, session_id, payload)
    log.info("session %s start (%s) subject=%s", short_id(session_id), visible(source),
             visible(session.get("subject") or "-"))
    return {"hookSpecificOutput": {"hookEventName": "SessionStart",
                                   "additionalContext": _opening(store, session, source)}}


# ---------------------------------------------------------------------- turn

def _codex_unstored(store: Store, payload: Mapping[str, Any], event: Any) -> dict[str, Any]:
    """A Codex turn event on a service that keeps no conversation copies. Its fields are checked as they always
    are and its session has to be one the service knows. Then nothing is stored, not even the event's id or a
    hash of its text, and the receipt says so, so that the sender does not send it again."""
    if event not in ("UserPromptSubmit", "Stop", "Interrupt"):
        raise HookError("invalid hook_event_name")
    session, subject, event_id = _codex_fields(store, payload)
    if event != "Interrupt" or payload.get("turn_id") is not None:
        _codex_string(store, payload, "turn_id", _CODEX_TURN_ID)
    if event != "Interrupt":
        text = payload.get(_CODEX_TEXT[event])
        if not isinstance(text, str) or not text:
            raise HookError(f"invalid or missing {_CODEX_TEXT[event]}")
    try:
        store.codex_scope(session, subject)
    except StoreError as exc:
        raise HookError(str(exc)) from None
    return {"session": session, "event_id": event_id, "turn": 0, "stored": "nothing", "repeat": False,
            "copies": "off"}


def hook_turn(store: Store, payload: Mapping[str, Any], *, surface: str = "code",
              background: bool = False, copies: bool = True,
              stretch_chars: int = DEFAULT_STRETCH_CHARS) -> dict[str, Any]:
    """Returns a small dict for logs and tests: what was stored and whether a job was queued. With *copies* off
    (CHRONICLE_CONVERSATION_COPIES) no prompt and no reply is stored, no turn is counted and no job is queued:
    the session is registered when it is new, and that is all. A stretch closes at CHECKPOINT_EVERY turns or at
    *stretch_chars* of clipped text, and is queued with its ingest."""
    if surface == "codex":
        event = payload.get("hook_event_name")
        if not copies:
            return _codex_unstored(store, payload, event)
        if event == "Interrupt":
            receipt = _codex_lifecycle(store, payload, "Interrupt")
            _note_client_model(store, receipt["session"], payload)
            _codex_checkpoints(store, receipt["session"], background, stretch_chars)
            if not payload.get("turn_id"):
                receipt["warning"] = "interrupt_missing_turn_id"
            return receipt
        if event not in ("UserPromptSubmit", "Stop"):
            raise HookError("invalid hook_event_name")
        session, subject, event_id = _codex_fields(store, payload)
        turn_id = _codex_string(store, payload, "turn_id", _CODEX_TURN_ID)
        field = _CODEX_TEXT[event]
        text = payload.get(field)
        if not isinstance(text, str) or not text:
            raise HookError(f"invalid or missing {field}")
        digest = _codex_digest(payload)
        text_hash = hashlib.sha256(text.encode("utf-8")).hexdigest()
        try:
            receipt = store.record_codex_event(session, subject, turn_id, event_id, event, text, digest, text_hash)
            if not receipt.get("repeat"):
                _note_client_model(store, session, payload, receipt.get("turn"))
            # Run even on replay: a crash after the durable event but before queueing is recoverable.
            _codex_checkpoints(store, session, background, stretch_chars)
        except StoreError as exc:
            raise HookError(str(exc)) from None
        return receipt
    session = _ensure_session(store, payload)
    event = str(payload.get("hook_event_name") or "")
    result: dict[str, Any] = {"session": session["id"], "event": event}

    if not copies:
        result["stored"] = "nothing"
        result["copies"] = "off"
        return result

    if event == "UserPromptSubmit":
        prompt = str(payload.get("prompt") or "")
        if not prompt:
            log.info("UserPromptSubmit for %s carried no prompt field; keys: %s", short_id(session["id"]),
                     _keys(payload))
        result["turn"] = store.record_prompt(session["id"], prompt)
        result["stored"] = "prompt"
        if not store.turn_kept(session["id"], result["turn"]):     # marked not to keep (marks.py): no text stored
            result["stored"] = "nothing"
            result["marked"] = True
        _note_client_model(store, session["id"], payload, result["turn"])
        return result

    if event == "Stop":
        reply = str(payload.get("last_assistant_message") or "")
        if not reply:
            log.info("Stop for %s carried no last_assistant_message; keys: %s", short_id(session["id"]),
                     _keys(payload))
        n, closed = store.close_turn(session["id"], reply)
        result["turn"] = n
        if not closed:
            log.info("session %s: the reply to turn %d came again; nothing stored", short_id(session["id"]), n)
            result["stored"] = "nothing"
            result["repeat"] = True
            return result
        result["stored"] = "reply"
        if not store.turn_kept(session["id"], n):
            result["stored"] = "nothing"
            result["marked"] = True
        _note_client_model(store, session["id"], payload, n)
        if not background:
            store.settle_checkpoints(session["id"])
            return result
        start = store.checkpoint_covered(session["id"]) + 1
        fresh = store.get_session(session["id"]) or session
        for a, b in stretches_for(store, session["id"], start, n, stretch_chars, closed=False):
            job = queue_stretch(store, fresh, a, b)
            result.setdefault("job", job)
            if job is not None:
                log.info("session %s turn %d: checkpoint job %d queued for turns %d to %d", short_id(session["id"]),
                         n, job, a, b)
        return result

    log.info("turn hook for %s with %s; keys: %s", short_id(session["id"]),
             f"unexpected event {visible(event)}" if event else "no event", _keys(payload))
    result["stored"] = "nothing"
    return result


# ---------------------------------------------------------------------- end

def hook_end(store: Store, payload: Mapping[str, Any], *, surface: str = "code",
             background: bool = False, stretch_chars: int = DEFAULT_STRETCH_CHARS,
             older: bool = False) -> dict[str, Any]:
    """A session's end. *older*: a Codex end that the hook marked older than a start or resume of its session that
    the service already took (bridge.py). It is stored as received and closes nothing, since the session goes on.
    A Claude Code end is never marked: only a Codex end waits in the outbox."""
    if surface == "codex":
        receipt = _codex_lifecycle(store, payload, "SessionEnd", older=older)
        _codex_checkpoints(store, receipt["session"], background, stretch_chars)
        if not older:                       # an older end closes nothing, and a start after it stays the one it was
            _forget_openings(store, receipt["session"])
        return receipt
    session = _ensure_session(store, payload)
    _forget_openings(store, session["id"])
    fresh = store.get_session(session["id"]) or session
    turn_count = int(fresh.get("turn_count") or 0)
    result: dict[str, Any] = {"session": session["id"], "reason": str(payload.get("reason") or ""), "job": None}
    if background:
        start = store.checkpoint_covered(session["id"]) + 1     # after every turn a checkpoint or its job holds
        for a, b in stretches_for(store, session["id"], start, turn_count, stretch_chars, closed=True):
            job = queue_stretch(store, fresh, a, b)
            if result["job"] is None:
                result["job"] = job
    else:
        store.settle_checkpoints(session["id"])
    store.end_session(session["id"])
    log.info("session %s ended (%s) after %d turns%s", short_id(session["id"]),
             visible(result["reason"]) or "no reason", turn_count,
             f", final checkpoint job {result['job']}" if result["job"] else "")
    return result
