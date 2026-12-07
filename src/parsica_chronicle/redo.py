"""The redo: failed checkpoint and ingest jobs, run again by hand.

chronicle redo lists every failed checkpoint or ingest job that is not cleared and whose
stretch is not yet in the store, each with its session, its turns (live or archived), the
size of its input as the checkpoint prompt renders it, and the lengths the models wrote. Then it
queues each one again under its own target: the checkpoint and, when the session has ingest on,
its ingest right after it. --dry-run lists and queues nothing. --run works the queued jobs in
this process with the background work's settings and keys, enrich jobs included, for a restored
copy where no service runs, and prints every checkpoint it wrote; without it the service's worker
takes the jobs live and /health shows them go. Each entry is dated at its stretch's last turn, as
the checkpoint job always is. Safe to run twice: a redo that lands clears the failed job
(store.finish_job marks it), and the next run finds nothing to redo.
"""

from __future__ import annotations

import re
import time
from typing import Any, Callable

from . import mirror
from .config import Config
from .llm import Transport
from .store import Store
from .worker import Worker

_LENGTHS = re.compile(r"the checkpoint is ([\d,]+) characters")
WAIT_SECONDS = 5.0              # between looks at the queue while a retried job waits for its run_after


def failed_stretches(store: Store, *, clip: int = mirror.TURN_CHARS) -> list[dict[str, Any]]:
    """Every failed checkpoint or ingest job that is not cleared, oldest first, with what the redo needs to know:
    the session, the stretch, how many turns it has and where they live, its input size, the lengths the models
    wrote, and whether the store already holds the stretch (then there is nothing to redo, only to clear)."""
    out: list[dict[str, Any]] = []
    for job in store.failed_mirror_jobs():
        item: dict[str, Any] = {"job": job, "target": job["target"], "kind": job["kind"], "problem": None}
        try:
            session_id, start, end = mirror.parse_target(job["target"])
        except mirror.JobRefused as exc:
            item["problem"] = str(exc)
            out.append(item)
            continue
        session = store.get_session(session_id)
        if session is None:
            item["problem"] = f"the session {session_id} is not in the store"
            out.append(item)
            continue
        turns = store.turns_between(session_id, start, end)
        sizes = store.turn_sizes(session_id, start, end, clip=clip)
        item.update(
            session=session, start=start, end=end, turns=len(mirror.usable(turns)),
            archived=sum(1 for t in turns if t.get("archived")), chars=sum(size for _n, size in sizes),
            lengths=[int(n.replace(",", "")) for n in _LENGTHS.findall(str(job.get("last_error") or ""))],
        )
        if job["kind"] == "checkpoint":
            item["done"] = store.checkpoint_entry(session_id, start, end) is not None
        else:
            receipt = store.ingest_receipt(session_id, start, end)      # read: its receipt says so, unless the
            item["done"] = receipt is not None and receipt["outcome"] != "open"     # judge's comparisons are owed
        out.append(item)
    return out


def report(items: list[dict[str, Any]]) -> list[str]:
    """One line per failed job, for the terminal."""
    if not items:
        return ["nothing to redo: no failed checkpoint or ingest job is open"]
    lines = [f"{len(items)} failed job(s) open: {sum(1 for i in items if i['kind'] == 'checkpoint')} checkpoint, "
             f"{sum(1 for i in items if i['kind'] == 'ingest')} ingest"]
    for item in items:
        job = item["job"]
        head = f"job {job['id']}  {item['kind']} {item['target']}  failed {str(job.get('done_at') or '')[:10]}"
        if item["problem"]:
            lines.append(f"{head}  cannot be redone: {item['problem']}")
            continue
        where = ("archived" if item["archived"] == item["turns"] else "live" if not item["archived"]
                 else "live and archived")
        wrote = (", the models wrote " + ", ".join(f"{n:,}" for n in item["lengths"]) + " characters"
                 if item["lengths"] else "")
        state = "already in the store, nothing to redo" if item["done"] else "to redo"
        lines.append(f"{head}  {item['turns']} turns ({where}), {item['chars']:,} characters of input{wrote}  {state}")
    return lines


def queue(store: Store, items: list[dict[str, Any]]) -> list[str]:
    """Queue each stretch again under its own target: a failed checkpoint job gets the checkpoint and, with ingest
    on, its ingest; a failed ingest job gets the ingest alone. A stretch the store already holds is skipped, and
    so is one already queued. Returns the targets queued."""
    queued: list[str] = []
    seen: set[tuple[str, str]] = set()
    for item in items:
        if item["problem"] or item["done"] or (item["kind"], item["target"]) in seen:
            continue
        seen.add((item["kind"], item["target"]))
        session = item["session"]
        if item["kind"] == "checkpoint":
            if mirror.queue_stretch(store, session, item["start"], item["end"]) is not None:
                queued.append(item["target"])
        elif session.get("ingest_on") and store.queue_job("ingest", item["target"]) is not None:
            queued.append(item["target"])
    return queued


def run(store: Store, config: Config, transport: Transport | None = None, *,
        sleep: Callable[[float], None] = time.sleep, waits: int | None = None) -> dict[str, Any]:
    """Work the queue in this process until it is empty: the redone stretches, the enrich jobs they queue, and
    anything else queued in the store (a restored copy's queue is the point). *transport* stands in for every
    provider's own, for tests; left out, each provider in the chain gets the transport for its wire. A retried job
    waits for its run_after; the loop looks again every WAIT_SECONDS, at most *waits* times when given. Returns
    what ran."""
    worker = Worker(store, config, transport, poll_seconds=0.05)
    ran = looked = 0
    waiting = 0
    while True:
        if worker.run_once():
            ran += 1
            if worker.state != "stopped":
                continue                    # a stopped worker (no key left) has put its job back: the run ends
        counts = store.job_counts()
        waiting = sum(states.get("queued", 0) + states.get("running", 0) for states in counts.values())
        if not waiting or worker.state == "stopped" or (waits is not None and looked >= waits):
            break
        looked += 1
        sleep(WAIT_SECONDS)
    return {"ran": ran, "left": waiting, "worker": worker.status()}


def landed(store: Store, targets: list[str]) -> list[dict[str, Any]]:
    """For each target redone: the checkpoint the store now holds, or None, and the records its ingest wrote."""
    out = []
    for target in targets:
        session_id, start, end = mirror.parse_target(target)
        entry = store.checkpoint_entry(session_id, start, end)
        ref = mirror.stretch_ref(session_id, start, end)
        with store.connect() as conn:
            records = conn.execute(
                "SELECT COUNT(*) AS n FROM records r, json_each(r.refs) WHERE r.session = ? AND json_each.value = ?",
                (session_id, ref),
            ).fetchone()["n"]
        job = store.latest_job("checkpoint", target)
        out.append({"target": target, "entry": entry, "records": int(records),
                    "state": job["state"] if job else "not queued", "error": (job or {}).get("last_error")})
    return out
