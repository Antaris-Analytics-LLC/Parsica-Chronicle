"""A fake API transport for the worker, the compare and the check. Nothing here reaches the network."""

from __future__ import annotations

import json
import threading
from typing import Any

from parsica_chronicle.llm import CallError, Reply
from parsica_chronicle.mirror import INGEST_MARK

KEY_A = "fake-key-" + "a" * 12          # plain strings: never stored, never sent anywhere
KEY_B = "fake-key-" + "b" * 12


def good_output(**overrides: Any) -> dict[str, Any]:
    out = {
        "subject": "chronicle",
        "tags": ["enrichment", "worker_pool", "Background Jobs"],
        "gist": "The server fills search metadata for each memory on its own, without spending a session's tokens.",
        "keywords": ["enrichment worker", "background jobs", "search metadata", "haiku enrichment",
                     "jobs table", "model fallback", "gist", "keywords"],
        "search_queries": ["How does Chronicle enrich records on the server?",
                           "Which model chain does the enrichment worker use?",
                           "Where does the worker write gist and keywords?"],
        "entities": ["Chronicle", "jobs table"],
        "anchors": [],
        "open": ["the compare has not run yet"],
    }
    out.update(overrides)
    return out


def checkpoint_output(**overrides: Any) -> dict[str, Any]:
    out = {
        "done": ["Wrote the sightings table in parsica_chronicle/store.py."],
        "decided": ["The ingest cap is a setting, CHRONICLE_INGEST_CAP, 10 by default"],
        "ruled_out": [],
        "open": ["Whether 10 records per stretch is too few"],
        "next": ["Write the worker tests", "Open the pull request"],
    }
    out.update(overrides)
    return out


INGEST_RECORDS = (
    ("decision", "The ingest cap is a setting, CHRONICLE_INGEST_CAP, with 10 records per stretch by default."),
    ("reference", "parsica_chronicle/mirror.py holds the checkpoint and ingest prompts and their schemas."),
)


def ingest_output(*records: tuple[str, str]) -> dict[str, Any]:
    return {"records": [{"kind": kind, "text": text} for kind, text in (records or INGEST_RECORDS)]}


def judge_output(*judgments: tuple[int, str, str]) -> dict[str, Any]:
    """The judge's reply: (candidate number, label, record id) each; none means every candidate is new."""
    return {"judgments": [{"n": n, "label": label, "id": rid} for n, label, rid in judgments]}


def by_job(checkpoint: Any = None, ingest: Any = None, enrich: Any = None, judge: Any = None):
    """A reply for any call, told apart by its user prompt: each job gets its own output, or the Reply or
    error given for it. Checkpoint, ingest and judge prompts are mirror.py's; anything else is an enrichment.
    The judge's default says every candidate is new."""
    def reply(model: str, user: str) -> Any:
        if INGEST_MARK in user:
            item = ingest if ingest is not None else ingest_output()
        elif "Candidates and the records search found near each:" in user:
            item = judge if judge is not None else judge_output()
        elif "Previous checkpoint" in user:
            item = checkpoint if checkpoint is not None else checkpoint_output()
        else:
            item = enrich if enrich is not None else good_output()
        if callable(item) and not isinstance(item, (Reply, Exception)):
            item = item(model, user)
        return item if isinstance(item, (Reply, Exception)) else ok_reply(model, item)
    return reply


def ok_reply(model: str, data: dict[str, Any] | None = None, tokens: tuple[int, int] = (800, 400)) -> Reply:
    return Reply(model=model, text=json.dumps(data or good_output()), stop_reason="end_turn",
                 input_tokens=tokens[0], output_tokens=tokens[1])


def refusal(model: str, category: str = "cyber") -> Reply:
    return Reply(model=model, text="", stop_reason="refusal", refusal_category=category,
                 input_tokens=700, output_tokens=5)


class FakeTransport:
    """Answers from a script per model (a list of Reply, CallError or callables), else a good reply."""

    def __init__(self, script: dict[str, list[Any]] | None = None, default: Any = None):
        self.script = {k: list(v) for k, v in (script or {}).items()}
        self.default = default
        self.calls: list[dict[str, Any]] = []
        self._lock = threading.Lock()

    def create(self, *, api_key: str, model: str, effort: str | None, max_tokens: int, system: str,
               user: str, schema: Any) -> Reply:
        with self._lock:
            self.calls.append({"api_key": api_key, "model": model, "effort": effort, "max_tokens": max_tokens,
                               "system": system, "user": user})
            queue = self.script.get(model)
            item = queue.pop(0) if queue else self.default
        if callable(item) and not isinstance(item, (Reply, Exception)):
            item = item(model, user)
        if item is None:
            item = ok_reply(model)
        if isinstance(item, Exception):
            raise item
        return item


def transient(status: int = 529) -> CallError:
    return CallError("transient", f"{status} overloaded", status)


def key_error(status: int = 401) -> CallError:
    return CallError("key", f"{status} invalid x-api-key", status)


def model_error(status: int = 404) -> CallError:
    return CallError("model", f"{status} model not found", status)
