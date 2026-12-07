"""The worker: a pool of threads in the service process that drains the jobs table.

Each thread takes the next queued job whose run_after has passed (highest
priority first, then oldest), in one transaction, so no two threads take the
same job; checkpoint and ingest jobs of one session run one at a time, in order.
A write wakes the pool at once; otherwise each thread looks again every few
seconds. Three kinds of job (mirror.py has the last two):
  enrich      search metadata for a record or a journal entry
  checkpoint  a stretch of a Claude Code session's turns becomes a journal checkpoint, from the turn
              after the session's last checkpoint
  ingest      the same stretch becomes records; queued with its checkpoint, right after it, so a
              failed checkpoint holds no ingest back

Every few minutes one thread also queues the final checkpoint of each session
idle for two hours (mirror.queue_idle_checkpoints).

How a job ends:
  done      the handler finished, or found nothing to do (already enriched)
  queued    every model failed and at least one failure was not a refusal (a rate limit, an
            overload, a server error, a dropped connection, a rejected request, output cut
            short or unusable): tried again after 1 minute, then 3, then 5; the fourth
            failure is final. Nothing is retried hours later; catching up is by hand.
  failed    every model refused, or the credential gate refused the output (JobRefused):
            final at once, with the reason; it stays on /health's list for good. Until it is
            cleared, every session opening and every memory_open reply starts with a line that
            counts the open failures (render.failure_line). A later job of the same kind and
            target that finishes clears it (the redo), or it is cleared by hand
            (chronicle jobs clear); the clear is recorded on the row, and the row stays

The pool starts only with the background work on: CHRONICLE_PROVIDER names the
API to call. Without it the pool stays off whatever keys the environment holds,
nothing is queued for it, and no model is called. With the background work on
and no API key, or without that API's SDK installed, the pool does not start
either: jobs keep queuing and /health says why. When every key has been
disabled (401, 402, 403) the pool stops the same way, and the job it held goes
back to the queue.

Every API call is one row in calls (model, key label, tokens, dollars, outcome),
and the job keeps its own token totals.

The service's worker takes all three kinds. A worker made with kinds takes only
those.
"""

from __future__ import annotations

import logging
import threading
import time
from datetime import datetime, timedelta
from typing import Any, Callable, Mapping, Sequence

from . import enrich, linkcheck, mirror
from .config import Config
from .engine import Engine
from .engine.ranker import RankerEngine
from .llm import (Attempt, ChainFailed, KeyRing, Link, ModelChain, NoKeys, OutOfRoom, Result, Transport,
                  clean_error, sdk_missing, transport_for)
from .store import READINGS_ON, IngestDone, Store, iso, short_id, utcnow, visible

log = logging.getLogger("parsica_chronicle.worker")

BACKOFF_SECONDS = (60, 180, 300)
MAX_ATTEMPTS = len(BACKOFF_SECONDS) + 1
POLL_SECONDS = 5.0
SWEEP_SECONDS = 300.0           # how often the idle-session sweep runs
THINKING_CUTS = "thinking_cuts" # the counter /health shows: replies cut at their limit by the model's thinking


def chain_links(config: Config, transport: Transport | None = None,
                transports: Mapping[str, Transport] | None = None,
                rings: Mapping[str, KeyRing] | None = None) -> tuple[Link, ...]:
    """The chain as the background work walks it: each model with its provider's transport, keys and effort. None
    with the background work off. *rings* are the key rings to share, the worker's; left out, each provider gets its
    own (the duplicates report, which calls one model outside the worker)."""
    rings = rings if rings is not None else {endpoint.provider: KeyRing(endpoint.keys) for endpoint in config.endpoints}
    made: dict[str, Transport] = {}
    links: list[Link] = []
    for target in config.chain if config.background else ():
        endpoint = config.endpoint(target.provider)
        if target.provider not in made:
            made[target.provider] = (transports or {}).get(target.provider) or transport or transport_for(endpoint)
        rate = config.price if not links else None      # the price settings are the main model's
        links.append(Link(config.label(target), target.model, made[target.provider], rings[target.provider],
                          endpoint.effort, target.provider, rate))
    return tuple(links)


def _job_name(job: Mapping[str, Any]) -> str:
    """A job as its log lines name it: its kind and its target, the target made visible (store.visible), since the
    session id in a checkpoint's or an ingest's target is the one its client gave."""
    return f"{job['kind']} {visible(str(job['target']))}"


class Worker:
    def __init__(self, store: Store, config: Config, transport: Transport | None = None, *,
                 transports: Mapping[str, Transport] | None = None,
                 poll_seconds: float = POLL_SECONDS, kinds: Sequence[str] | None = None,
                 engine: Engine | None = None, clock: Callable[[], datetime] = utcnow):
        """*transport* stands in for every provider's own, and *transports* for the providers it names: a test
        passes one or the other. Left out, each provider in the chain gets the transport for its wire. *engine* is
        the search the judge asks for each candidate's nearest records: the service shares its own. *clock* is the
        time the worker reads when it takes a job and when it sets a retry's: the real one, unless a test holds it
        still, so that a wait it measures is the wait the worker set, however slow the machine."""
        self.store = store
        self.clock = clock
        self.config = config
        self.engine = engine or RankerEngine(store)
        self._given_transport = transport is not None or transports is not None
        # One key ring for each provider in the chain, shared by that provider's models.
        self.rings = {endpoint.provider: KeyRing(endpoint.keys) for endpoint in config.endpoints}
        self.ring = self.rings.get(config.provider) or KeyRing(config.api_keys)     # the main provider's
        self.links = self._links(transport, transports or {})
        self.transport = self.links[0].transport if self.links else transport
        self._effort_of = {link.label: link.effort for link in self.links}
        self.poll_seconds = poll_seconds
        handlers: dict[str, Callable[[Mapping[str, Any], ModelChain], None]] = {
            "enrich": self._enrich, "checkpoint": self._checkpoint, "ingest": self._ingest,
            "link_check": self._link_check,
        }
        if kinds is not None:
            unknown = sorted(set(kinds) - set(handlers))
            if unknown:
                raise ValueError(f"the worker has no handler for {', '.join(unknown)}")
            handlers = {kind: handler for kind, handler in handlers.items() if kind in kinds}
        self.handlers = handlers
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._threads: list[threading.Thread] = []
        self._lock = threading.Lock()
        self._next_sweep = 0.0
        self.state = "off"
        self.reason = "not started"
        store.add_job_listener(self._on_queue)

    # ------------------------------------------------------------------ lifecycle

    @property
    def kinds(self) -> tuple[str, ...]:
        return tuple(self.handlers)

    def _links(self, transport: Transport | None, transports: Mapping[str, Transport]) -> tuple[Link, ...]:
        """The chain as the worker walks it, on the worker's own key rings."""
        return chain_links(self.config, transport, transports, self.rings)

    def start(self) -> None:
        if not self.config.background:
            self._set("off", "the background work is off (CHRONICLE_PROVIDER is not set); nothing is queued "
                             "and no model is called")
            log.info("worker off: the background work is off (CHRONICLE_PROVIDER is not set)")
            return
        if not any(ring.configured for ring in self.rings.values()):
            names = ", ".join(dict.fromkeys(endpoint.key_var for endpoint in self.config.endpoints))
            notes = "".join(f"; {note}" for note in self.config.notes)
            self._set("off", f"no API key is configured ({names}){notes}; jobs keep queuing")
            log.warning("worker off: no API key is configured; jobs keep queuing")
            return
        missing = None if self._given_transport else next(
            (found for found in map(sdk_missing, self.rings) if found), None)
        if missing:
            self._set("off", f"{missing}; jobs keep queuing")
            log.warning("worker off: %s; jobs keep queuing", missing)
            return
        moved = self.store.requeue_running()
        if moved:
            log.info("worker: %d job(s) left running by the last stop went back to the queue", moved)
        self._stop.clear()
        self._set("on", None)
        for n in range(self.config.worker_concurrency):
            thread = threading.Thread(target=self._loop, name=f"chronicle-worker-{n + 1}", daemon=True)
            self._threads.append(thread)
            thread.start()
        log.info("worker on: %d thread(s), models %s, effort %s, %d key(s)", self.config.worker_concurrency,
                 ", ".join(self.config.models), self.config.effort,
                 sum(ring.configured for ring in self.rings.values()))

    def stop(self, timeout: float = 10.0) -> None:
        self._stop.set()
        self._wake.set()
        for thread in self._threads:
            thread.join(timeout)
        self._threads.clear()
        if self.state == "on":
            self._set("off", "stopped with the service")

    def _set(self, state: str, reason: str | None) -> None:
        with self._lock:
            self.state, self.reason = state, reason

    def _on_queue(self, kind: str) -> None:
        if kind in self.handlers:
            self._wake.set()

    def _loop(self) -> None:
        while not self._stop.is_set():
            self._maybe_sweep()
            try:
                worked = self.run_once()
            except Exception:  # noqa: BLE001 - one bad job never ends the thread
                log.exception("worker: unexpected error outside a job")
                worked = False
            if not worked and not self._stop.is_set():
                self._wake.wait(self.poll_seconds)
                self._wake.clear()

    def _maybe_sweep(self) -> None:
        """The idle-session sweep, by one thread at a time, every SWEEP_SECONDS."""
        with self._lock:
            if time.monotonic() < self._next_sweep:
                return
            self._next_sweep = time.monotonic() + SWEEP_SECONDS
        try:
            self.sweep()
        except Exception:  # noqa: BLE001 - a failed sweep waits for the next one
            log.exception("worker: the idle-session sweep failed")

    def sweep(self, now: datetime | None = None) -> list[str]:
        """Queue the final checkpoint of each session idle for two hours. Tests call this directly."""
        queued = mirror.queue_idle_checkpoints(self.store, now, limit=self.config.stretch_chars)
        for target in queued:
            log.info("idle session: final checkpoint queued for %s", visible(target))
        return queued

    # ------------------------------------------------------------------ jobs

    def run_once(self) -> bool:
        """Take and run one job. Returns False when none was ready. Tests call this directly."""
        job = self.store.claim_job(self.kinds, now=iso(self.clock()))
        if job is None:
            return False
        chain = ModelChain(links=self.links, on_attempt=lambda attempt: self._record(job, attempt))
        try:
            self.handlers[job["kind"]](job, chain)
        except NoKeys as exc:
            self.store.retry_job(job["id"], str(exc), iso(self.clock()))     # runs first thing after a restart
            self._set("stopped", f"{exc}; fix the keys in the env file and restart the service")
            log.error("worker stopped: %s", exc)
            self._stop.set()
            self._wake.set()
        except ChainFailed as exc:
            if exc.retryable:
                self._retry(job, clean_error(str(exc)))
            else:                                      # every model refused: the same refusals again
                self.store.fail_job(job["id"], clean_error(str(exc)))
                log.warning("job %d (%s) failed: %s", job["id"], _job_name(job), visible(str(exc)))
        except mirror.JudgeOwed as exc:                # the records are in: only the judge is tried again
            if exc.retryable:
                self._retry(job, str(exc))
            else:
                self.store.fail_job(job["id"], str(exc))
                log.warning("job %d (%s) failed: %s", job["id"], _job_name(job), visible(str(exc)))
        except enrich.JobRefused as exc:
            self.store.fail_job(job["id"], str(exc))
            log.warning("job %d (%s) failed: %s", job["id"], _job_name(job), visible(str(exc)))
        except Exception as exc:  # noqa: BLE001 - logged, retried like a model failure
            log.exception("job %d (%s) raised", job["id"], _job_name(job))
            self._retry(job, f"{type(exc).__name__}: {clean_error(str(exc))}")
        else:
            cleared = self.store.finish_job(job["id"])
            if cleared:
                log.info("job %d (%s) done; it clears %d earlier failed job(s) of the same target", job["id"],
                         _job_name(job), cleared)
        return True

    def _retry(self, job: Mapping[str, Any], error: str) -> None:
        attempts = int(job["attempts"])
        if attempts >= MAX_ATTEMPTS:
            self.store.fail_job(job["id"], f"gave up after {attempts} attempts: {error}")
            log.warning("job %d (%s) failed after %d attempts: %s", job["id"], _job_name(job), attempts,
                        visible(error))
            return
        wait = BACKOFF_SECONDS[min(attempts, len(BACKOFF_SECONDS)) - 1]
        self.store.retry_job(job["id"], error, iso(self.clock() + timedelta(seconds=wait)))
        log.info("job %d (%s) will retry in %ds: %s", job["id"], _job_name(job), wait, visible(error))

    def _effort(self, label: str) -> str:
        """The effort a model in the chain is sent, as a usage row and an enrichment record it."""
        return self._effort_of.get(label) or self.config.effort

    def _record(self, job: Mapping[str, Any], attempt: Attempt) -> None:
        self.store.record_call(
            job_id=job["id"], purpose=job["kind"], model=attempt.model, effort=self._effort(attempt.model),
            key_label=attempt.key_label, input_tokens=attempt.input_tokens, output_tokens=attempt.output_tokens,
            cost_usd=attempt.cost_usd, outcome=attempt.outcome, detail=attempt.detail,
        )
        if attempt.input_tokens or attempt.output_tokens:
            self.store.add_job_tokens(job["id"], attempt.input_tokens, attempt.output_tokens)
        if attempt.thinking_cut:
            self.store.meta_increment(THINKING_CUTS)   # for /health: replies cut at their limit by thinking

    # ------------------------------------------------------------------ handlers

    def _enrich(self, job: Mapping[str, Any], chain: ModelChain) -> None:
        table, _, entry_id = str(job["target"]).partition(":")
        entry = self.store.entry_for_enrich(table, entry_id)
        if entry is None:
            raise enrich.JobRefused(f"{job['target']} is not in the store")
        if entry.get("system") or not str(entry.get("text") or "").strip():
            return                                     # page snapshots and empty text are not enriched
        if enrich.is_current(entry, self.config.model):
            return                                     # idempotent: already enriched with these settings
        subjects = self.store.known_subjects()
        result = chain.run(system=enrich.SYSTEM_PROMPT, user=enrich.user_prompt(entry, subjects),
                           schema=enrich.SCHEMA, max_tokens=enrich.MAX_TOKENS,
                           validate=enrich.validator(subjects, str(entry.get("text") or "")))
        enrich.apply(self.store, entry, result, effort=self._effort(result.model), job_id=job["id"])

    def _stretch(self, job: Mapping[str, Any]) -> tuple[dict[str, Any], int, int]:
        session_id, start, end = mirror.parse_target(job["target"])
        session = self.store.get_session(session_id)
        if session is None:
            raise enrich.JobRefused(f"the session {session_id} is not in the store")
        return session, start, end

    def _checkpoint(self, job: Mapping[str, Any], chain: ModelChain) -> None:
        session, start, end = self._stretch(job)
        sid = session["id"]
        start = max(start, int(session.get("last_checkpoint_turn") or 0) + 1)
        if start > end:
            return                                     # an earlier checkpoint already covers these turns
        turns = mirror.usable(self.store.turns_between(sid, start, end))
        if not turns or not mirror.holds_text(turns):
            self.store.mark_checkpoint_turn(sid, end)  # nothing was mirrored for them, or nothing is to be kept
            return
        written = self.store.checkpoint_entry(sid, start, end)
        if written is not None:                        # an earlier run wrote it: do what it left undone, no call
            if mirror.finish_checkpoint(self.store, written):
                log.info("checkpoint for %s turns %d to %d, written before: its enrichment queued", short_id(sid),
                         start, end)
        else:
            previous = self.store.checkpoint_before(sid, turns[-1]["created_at"])
            user = mirror.checkpoint_prompt(session, start, end, turns, previous, self.store.session_tags(sid))
            result = chain.run(system=mirror.CHECKPOINT_SYSTEM, user=user, schema=mirror.CHECKPOINT_SCHEMA,
                               max_tokens=mirror.CHECKPOINT_MAX_TOKENS, validate=mirror.checkpoint_validator(turns),
                               rewrite=mirror.checkpoint_rewrite)
            entry_id = mirror.apply_checkpoint(self.store, session, start, end, turns, result)
            if entry_id is None:
                log.info("checkpoint for %s turns %d to %d: the model found nothing to record", short_id(sid), start,
                         end)
        self.store.mark_checkpoint_turn(sid, end)      # the ingest was queued with this job (mirror.queue_stretch)

    def _ingest(self, job: Mapping[str, Any], chain: ModelChain) -> None:
        session, start, end = self._stretch(job)
        sid = session["id"]
        if not session.get("ingest_on"):
            return                                     # switched off after its stretch was queued
        if start == end:
            readings = self.store.readings(sid, start)
            if readings:
                # This job is a further reading of a turn its stretch already read (store layout 21): the middle
                # an older reading left out, or text that arrived late. It never reads the turn as a new stretch.
                # A reading that is not switched on (store.READINGS_ON) is left exactly as it is: nothing queues
                # one, and were a row here all the same, it is not read.
                for row in readings:
                    if not READINGS_ON.get(row["reading"]):
                        continue
                    if row["state"] == "due":
                        self._read_again(job, chain, session, start, row["reading"])
                    else:
                        mirror.follow_up(self.store, row["records"])   # what a run cut short left undone
                return
        receipt = self.store.ingest_receipt(sid, start, end)
        if receipt is not None and receipt["outcome"] == "open":
            self._judge_owed(chain, session, start, end, receipt)      # its records are in; the judge is owed
            return
        if receipt is not None:
            self._finish_ingest(session, start, end)   # an earlier run read this stretch: its receipt says so.
            return                                     # Do what that run left undone, with no call.
        turns = mirror.usable(self.store.turns_between(sid, start, end))
        if not turns or not mirror.holds_text(turns):
            return
        result, parts = self._extract(chain, session, start, end, turns)
        if result is None:                             # more than one reply can carry: each half on its own
            try:
                halves = mirror.split_stretch(self.store, session, start, end, turns, job=job.get("id"))
            except IngestDone as done:                 # another run of the same turns settled them meanwhile
                log.info("ingest for %s: %s", short_id(sid), visible(str(done)))
                self._finish_ingest(session, start, end)
                return
            log.info("ingest for %s turns %d to %d: more than one reply can carry; split into turns %s", short_id(sid),
                     start, end, " and ".join(f"{a} to {b}" for a, b in halves or ()))
            return
        judgments, verdict, owed = None, None, None
        candidates = result.data["records"]
        neighbors = mirror.nearest_records(self.engine, candidates, session.get("subject")) if candidates else []
        if any(neighbors):                                 # the judge: a second call on the same chain
            try:
                judgments, verdict = self._judge(chain, session, start, end, candidates, neighbors)
            except (ChainFailed, OutOfRoom) as exc:        # the records still land, and the comparisons are owed
                owed = exc
        try:
            outcome = mirror.apply_ingest(self.store, session, start, end, turns, result, judgments=judgments,
                                          judge=verdict, job=job.get("id"), owed=owed is not None, parts=parts)
        except IngestDone as exc:                      # another run of the same turns wrote them while this one read
            log.info("ingest for %s: %s", short_id(sid), visible(str(exc)))
            self._finish_ingest(session, start, end)
            return
        log.info("ingest for %s turns %d to %d: %s", short_id(sid), start, end,
                 ", ".join(f"{k} {v}" for k, v in outcome.items()))
        if owed is not None and outcome["written"]:
            raise self._owed(start, end, outcome["written"], owed)

    def _extract(self, chain: ModelChain, session: Mapping[str, Any], start: int, end: int,
                 turns: Sequence[Mapping[str, Any]]) -> tuple[Result | None, int]:
        """The records of a stretch, every turn read whole, and how many parts it was read in. None when the
        stretch has to go on as its two halves: its whole text is more than one call is given
        (mirror.INGEST_READ_CHARS), or its reply ran out of room. One turn cannot be halved by turns, so it is read
        in parts instead (_read_parts)."""
        limit = mirror.INGEST_READ_CHARS
        if mirror.whole_chars(turns) <= limit:
            try:
                return chain.run(system=mirror.INGEST_SYSTEM, user=mirror.ingest_prompt(session, start, end, turns),
                                 schema=mirror.INGEST_SCHEMA, max_tokens=mirror.INGEST_MAX_TOKENS,
                                 validate=mirror.ingest_validator(self.config.record_cap), stop_when_cut=True), 1
            except OutOfRoom as exc:
                if len(turns) > 1:
                    return None, 1
                if mirror.whole_chars(turns) <= mirror.PART_MIN_CHARS:
                    raise enrich.JobRefused(f"the records of turn {turns[0]['n']} ran out of room at "
                                            f"{exc.max_tokens} tokens, and one turn cannot be split; nothing was "
                                            "written") from exc
                limit = max(mirror.PART_MIN_CHARS, mirror.whole_chars(turns) // 2)
        elif len(turns) > 1:
            return None, 1
        return self._read_parts(chain, session, turns[0], mirror.turn_segments(turns[0]), mirror.PART_NOTE, limit)

    def _read_parts(self, chain: ModelChain, session: Mapping[str, Any], turn: Mapping[str, Any],
                    segments: Sequence[tuple[str, str]], note: str, limit: int) -> tuple[Result, int]:
        """One turn read in parts of at most *limit* characters, each a call of its own, and every part's records
        together as one result, with how many parts it took. A part whose records run out of room is cut in two
        and each is read; one of PART_MIN_CHARS or fewer that still runs out fails the job, and nothing of the
        turn is written.

        The chain is walked afresh for each part, so a fallback may answer one part and the first model the next.
        Each record keeps the model that answered the part it came from (its model key, which mirror.apply_ingest
        writes with it); the result's own model is the one that answered last, and names the turn's receipt."""
        waiting = mirror.pack_parts(segments, limit)
        raw: list[Any] = []
        records: list[dict[str, Any]] = []
        attempts: list[Attempt] = []
        answered, read = None, 0
        while waiting:
            body = waiting.pop(0)
            try:
                result = chain.run(system=mirror.INGEST_SYSTEM, user=mirror.part_prompt(session, turn, body, note),
                                   schema=mirror.INGEST_SCHEMA, max_tokens=mirror.INGEST_MAX_TOKENS,
                                   validate=mirror.ingest_validator(self.config.record_cap), stop_when_cut=True)
            except OutOfRoom as exc:
                if len(body) <= mirror.PART_MIN_CHARS:
                    raise enrich.JobRefused(f"the records of a part of turn {turn['n']} ran out of room at "
                                            f"{exc.max_tokens} tokens, and a part of {len(body):,} characters is "
                                            "not cut again; nothing was written") from exc
                waiting[:0] = mirror.halve(body)
                continue
            read += 1
            answered = result
            given = result.data["raw"]
            raw += given.get("records") if isinstance(given, Mapping) and isinstance(given.get("records"), list) else []
            records += [{**record, "model": enrich.answered_name(result, self.store.secrets)}
                        for record in result.data["records"]]
            attempts += result.attempts
        if answered is None:                           # nothing to read: an empty answer, as a model would give
            return Result(model=chain.models[0], requested_model=chain.models[0],
                          data={"raw": {"records": []}, "records": []}), 0
        return Result(model=answered.model, requested_model=answered.requested_model,
                      data={"raw": {"records": raw}, "records": records}, attempts=attempts,
                      answered=answered.answered), read

    def _read_again(self, job: Mapping[str, Any], chain: ModelChain, session: Mapping[str, Any], n: int,
                    reading: str) -> None:
        """A further reading of turn *n*, which its stretch already read (store layout 21). middle: only the middle
        of a long prompt or reply that the reading before ingest-5 left out. late: the whole turn, because text for
        it arrived after it was read. Its records are dated at the last turn of the stretch that first read it,
        judged like any others, and written in one transaction with the reading, so it is read once. A judge that
        gives no answer fails this try, and nothing is written until it answers."""
        sid = session["id"]
        turns = [t for t in mirror.usable(self.store.turns_between(sid, n, n)) if not t.get("nokeep")]
        segments = (mirror.middle_segments(turns[0]) if reading == "middle" else mirror.turn_segments(turns[0])) \
            if turns else []
        turn = turns[0] if turns else {"n": n, "created_at": None}
        result, parts = self._read_parts(chain, session, turn, segments, mirror.READING_NOTES[reading],
                                         mirror.INGEST_READ_CHARS)
        candidates = result.data["records"]
        neighbors = mirror.nearest_records(self.engine, candidates, session.get("subject")) if candidates else []
        judgments, verdict = None, None
        if any(neighbors):
            try:
                judgments, verdict = self._judge(chain, session, n, n, candidates, neighbors)
            except OutOfRoom as exc:
                raise mirror.JudgeOwed(f"the {reading} reading of turn {n} is not written yet: {exc} for one record "
                                       "of it at the judge; it is read again at the next try") from exc
        covering = self.store.covering_receipt(sid, n)
        last = self.store.turns_between(sid, covering["turns_to"], covering["turns_to"]) if covering else []
        dated = (last[0]["created_at"] if last else None) or turn.get("created_at")
        try:
            outcome = mirror.apply_ingest(self.store, session, n, n, [turn], result, judgments=judgments,
                                          judge=verdict, job=job.get("id"), reading=reading, dated=dated, parts=parts)
        except IngestDone as exc:                      # another run read it while this one did
            log.info("ingest for %s: %s", short_id(sid), visible(str(exc)))
            return
        log.info("ingest for %s turn %d, the %s reading: %s", short_id(sid), n, reading,
                 ", ".join(f"{k} {v}" for k, v in outcome.items()))

    def _judge(self, chain: ModelChain, session: Mapping[str, Any], start: int, end: int,
               candidates: Sequence[Mapping[str, Any]], neighbors: Sequence[Sequence[Mapping[str, Any]]]
               ) -> tuple[dict[int, tuple[str, str]], Any]:
        """The judge's answer for every candidate, by its number, and the last reply (for the model that gave it).
        A reply that runs out of room is asked again for each half of its candidates, and again if need be, so a
        large stretch is judged in as many calls as it takes. Raises OutOfRoom when one candidate alone runs out
        of room, and ChainFailed when every model fails: then no candidate's answer is used."""
        judgments: dict[int, tuple[str, str]] = {}
        verdict = None
        waiting = [list(range(len(candidates)))]
        while waiting:
            batch = waiting.pop()
            shown = [candidates[i] for i in batch]
            near = [neighbors[i] for i in batch]
            if not any(near):
                continue                                   # nothing was found near any of these: each is new
            try:
                verdict = chain.run(system=mirror.JUDGE_SYSTEM, schema=mirror.JUDGE_SCHEMA,
                                    user=mirror.judge_prompt(session, start, end, shown, near),
                                    max_tokens=mirror.JUDGE_MAX_TOKENS,
                                    validate=mirror.judge_validator(len(shown), near), stop_when_cut=True)
            except OutOfRoom:
                if len(batch) < 2:
                    raise
                half = len(batch) // 2
                waiting += [batch[half:], batch[:half]]
                log.info("ingest for %s turns %d to %d: the judge's reply ran out of room for %d records; asking "
                         "for each half", short_id(session["id"]), start, end, len(batch))
                continue
            for n, judgment in verdict.data["judgments"].items():
                judgments[batch[n - 1] + 1] = judgment
        return judgments, verdict

    @staticmethod
    def _owed(start: int, end: int, count: int, why: Exception) -> mirror.JudgeOwed:
        """The error that keeps a stretch's job from ending while its comparisons are owed."""
        reason = (f"the judge's reply ran out of room at {why.max_tokens} tokens for one record"
                  if isinstance(why, OutOfRoom) else clean_error(str(why)))
        return mirror.JudgeOwed(
            f"the {count} record(s) of turns {start} to {end} are written, each as new; the judge's comparisons "
            f"of them are still owed: {reason}",
            retryable=not isinstance(why, ChainFailed) or why.retryable)

    def _judge_owed(self, chain: ModelChain, session: Mapping[str, Any], start: int, end: int,
                    receipt: Mapping[str, Any]) -> None:
        """For a stretch whose records are in the store with the judge's comparisons still owed: ask the judge
        alone, with no second reading of the turns, and apply what it says. The stretch's own records are never
        shown to it as neighbors. A judge that fails again leaves the comparisons owed and the job not done."""
        sid = session["id"]
        records = [r for r in (self.store.get_record(i) for i in receipt["records"]) if r is not None]
        neighbors = mirror.nearest_records(self.engine, records, session.get("subject"), exclude=receipt["records"])
        judgments, verdict = None, None
        if any(neighbors):
            try:
                judgments, verdict = self._judge(chain, session, start, end, records, neighbors)
            except (ChainFailed, OutOfRoom) as exc:
                raise self._owed(start, end, len(records), exc) from exc
        try:
            outcome = mirror.settle_ingest(self.store, session, start, end, records, judgments, verdict)
        except IngestDone as exc:                      # another run settled them while this one asked
            log.info("ingest for %s: %s", short_id(sid), visible(str(exc)))
            return
        log.info("ingest for %s turns %d to %d, the judge's comparisons that were owed: %s", short_id(sid), start, end,
                 ", ".join(f"{k} {v}" for k, v in outcome.items()))

    def _finish_ingest(self, session: Mapping[str, Any], start: int, end: int) -> None:
        finished = mirror.finish_ingest(self.store, session, start, end)
        if any(finished.values()):
            log.info("ingest for %s turns %d to %d, read before: %s", short_id(session["id"]), start, end,
                     ", ".join(f"{k} {v}" for k, v in finished.items()))

    def _link_check(self, job: Mapping[str, Any], chain: ModelChain) -> None:
        _, _, link_id = str(job["target"]).partition(":")
        link = self.store.get_link(link_id)
        if link is None:
            raise enrich.JobRefused(f"{job['target']} is not in the store")
        if not linkcheck.needs_check(link):
            return                                     # confirmed or undone since it was queued: nothing to ask
        newer, older = linkcheck.entry(self.store, link["from_id"]), linkcheck.entry(self.store, link["to_id"])
        if newer is None or older is None:
            raise enrich.JobRefused(f"an entry that {link_id} joins is not in the store")
        result = chain.run(system=linkcheck.SYSTEM_PROMPT, user=linkcheck.user_prompt(link, newer, older),
                           schema=linkcheck.SCHEMA, max_tokens=linkcheck.MAX_TOKENS, validate=linkcheck.validator())
        outcome = linkcheck.apply(self.store, link, result)
        log.info("link %s (%s): %s by %s", link_id, link["kind"], outcome, result.model)

    # ------------------------------------------------------------------ status

    def status(self) -> dict[str, Any]:
        with self._lock:
            state, reason = self.state, self.reason
        out: dict[str, Any] = {
            "state": state,
            "provider": self.config.provider,
            "models": list(self.config.models),
            "effort": self.config.effort,
            "concurrency": self.config.worker_concurrency,
            "prompt_version": enrich.PROMPT_VERSION,
            "keys": [key for ring in self.rings.values() for key in ring.status()],
            "price": ({"in": self.config.price[0], "out": self.config.price[1], "model": self.config.model}
                      if self.config.price else None),
            "handles": list(self.kinds),
        }
        if reason:
            out["reason"] = reason
        if self.config.notes:
            out["notes"] = list(self.config.notes)
        return out
