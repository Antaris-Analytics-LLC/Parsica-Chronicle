"""The re-read: the middles of long turns that older readings left out.

NOT SWITCHED ON in this version (store.READINGS_ON): the plan below is made and printed, and nothing is queued,
by this module, by the command or by the store. Known problems in the reading itself stand against it; it is
switched on with those fixed. What follows describes it as built.

Before ingest-5 the records job was given each prompt and each reply in at most 6,000 characters,
its middle cut out, so what only that middle says never reached a model. chronicle reread finds
every turn, live or archived, with a prompt or a reply longer than that whose stretch was read that
way, and queues a reading of the middle alone (store.queue_reading, mirror.middle_segments). The
head and the tail were read, so only the text no model was given is sent, with a small margin
back into what was read so that no sentence is cut.

--dry-run lists what it would read, with the counts, and queues nothing. Without it each turn is
marked due and gets an ingest job, which the service's worker takes; --run works them in this
process, for a restored copy where no service runs.

The turns are picked when it runs, by their length, so anything written since the last run is
caught. Safe to run twice: a middle is read once, and a turn already read whole needs none. A
turn whose stretch was never read at all is not this command's, and the list says whose it is:
chronicle redo's, when a failed job covers it (redo queues the stretch again, and it is then read
whole); or nobody's yet, when its job still waits or its stretch has not closed.

The records a reading writes carry reading:middle among their refs beside the turn they came
from, are dated at the last turn of the stretch that first read the turn, and go through the
duplicate gates and the judge like any others. The checkpoints of those stretches were written
from the same cut text and are not written again.
"""

from __future__ import annotations

from typing import Any

from . import mirror
from .extras import program
from .store import Store, short_session

TO_READ = "to read"
# {program} stands for the program as this computer finds it (extras.program): report puts it in as it says the line.
STATES = (
    (TO_READ, "to read: read before with the middle left out"),
    ("queued", "queued: a reading of the middle already waits"),
    ("read", "read: the middle was read by an earlier run"),
    ("whole", "read whole: nothing was left out"),
    ("for redo", "never read, a failed job covers it: {program} redo queues its stretch again, read whole"),
    ("waiting", "never read yet: its job waits, or its stretch has not closed; it is read whole then"),
    ("never read", "never read, and no job is left for it"),
    ("ingest off", "left alone: the session has ingest off"),
    ("no session", "left alone: the session is not in the store"),
)


def plan(store: Store, *, limit: int = mirror.TURN_CHARS) -> list[dict[str, Any]]:
    """Every turn with a prompt or a reply longer than *limit* characters, oldest first, with where it stands:
    its session, number, time, how many characters the cut reading left out, and its state, one of STATES. No text
    is read out of the store."""
    sessions: dict[str, Any] = {}
    items: list[dict[str, Any]] = []
    spans: dict[str, list[tuple[int, int, dict[str, Any]]]] = {}       # each session's checkpoint and ingest jobs
    for kind in ("checkpoint", "ingest"):
        for job in store.jobs(kind=kind):
            try:
                session_id, start, end = mirror.parse_target(job["target"])
            except mirror.JobRefused:
                continue
            spans.setdefault(session_id, []).append((start, end, job))
    for turn in store.long_turns(limit):
        sid, n = str(turn["session"]), int(turn["n"])
        if sid not in sessions:
            sessions[sid] = store.get_session(sid)
        session = sessions[sid]
        unread = sum(max(0, int(turn[key] or 0) - limit) for key in ("prompt_chars", "reply_chars"))
        middle = [row for row in store.readings(sid, n) if row["reading"] == "middle"]
        receipt = store.covering_receipt(sid, n)
        if session is None:
            state = "no session"
        elif middle:
            state = "queued" if middle[0]["state"] == "due" else "read"
        elif receipt is None:
            over = [job for start, end, job in spans.get(sid, ()) if start <= n <= end]
            if any(job["state"] == "failed" and not job.get("cleared_at") for job in over):
                state = "for redo"
            elif not over or any(job["state"] in ("queued", "running") for job in over):
                state = "waiting"
            else:
                state = "never read"
        elif mirror.read_whole(receipt.get("prompt_version")):
            state = "whole"
        elif not session.get("ingest_on"):
            state = "ingest off"
        else:
            state = TO_READ
        items.append({"session": sid, "n": n, "created_at": turn["created_at"], "unread": unread,
                      "archived": bool(turn["archived"]), "state": state})
    return items


def report(items: list[dict[str, Any]], *, limit: int = mirror.TURN_CHARS) -> list[str]:
    """The plan for the terminal: a line per state with its turns and characters, then each turn to read."""
    if not items:
        return [f"nothing to re-read: no turn has a prompt or a reply over {limit:,} characters"]
    lines = [f"{len(items)} turn(s) have a prompt or a reply over {limit:,} characters, in "
             f"{len({item['session'] for item in items})} session(s)"]
    for state, words in STATES:
        found = [item for item in items if item["state"] == state]
        if found:
            lines.append(f"  {len(found)} {words.format(program=program())}: "
                         f"{sum(item['unread'] for item in found):,} characters")
    for item in items:
        if item["state"] == TO_READ:
            lines.append(f"    {short_session(item['session'])} turn {item['n']}  {str(item['created_at'])[:10]}  "
                         f"{item['unread']:,} characters never read" + ("  (archived)" if item["archived"] else ""))
    return lines


def queue(store: Store, items: list[dict[str, Any]]) -> list[str]:
    """Mark each turn to read as due and queue its ingest job. Returns the targets queued, as <session>:<n>-<n>."""
    queued: list[str] = []
    for item in items:
        if item["state"] == TO_READ and store.queue_reading(item["session"], item["n"], "middle", item["unread"]):
            queued.append(f"{item['session']}:{item['n']}-{item['n']}")
    return queued
