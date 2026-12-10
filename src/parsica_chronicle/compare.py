"""enrich --compare and enrich --check: models side by side, without touching the store.

The compare samples entries across subjects, runs each model on each entry with
the enrichment prompt, and writes a Markdown file to read and a JSON file to
keep: every model's output, tokens, dollars, seconds, and every refusal with
its category. A quarter of the sample, at least, comes from entries about
security or machine learning, since benign work in both can trip the safety
classifiers. The store is only read; no call is recorded in it.

The check sends one harmless note to a model and prints whether it answered,
so a key, a model id or structured output that does not work shows up before
any job runs. Every model asked is a paid call, so the command asks the main
model alone unless it is told to ask the fallbacks too (--check --fallbacks).
"""

from __future__ import annotations

import json
import random
import re
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

from . import enrich
from .config import ApiKey
from .gates import mask_credentials
from .llm import CallError, KeyRing, Reply, Transport, clean_error, cost_usd

# Words that mark an entry as about security or machine learning. Plain "model" and "agent" are left
# out on purpose: plenty of ordinary notes mention a product model or a booking agent.
SECURITY_OR_ML = re.compile(
    r"\b(?:secur\w*|credential\w*|secret\w*|exploit\w*|attack\w*|vulnerab\w*|malware|inject\w*|jailbreak\w*|"
    r"guard\w*|sandbox\w*|bypass\w*|cyber\w*|red.team\w*|threat\w*|pentest\w*|privilege\w*|"
    r"machine.learning|training|embedding\w*|classifier\w*|benchmark\w*|llms?|neural|fine.tun\w*|"
    r"ablation\w*|bm25|ranker|rerank\w*|inference|recall@\d|mrr|language.models?)\b",
    re.IGNORECASE,
)
SENSITIVE_SHARE = 4            # at least one in four sampled entries is about security or machine learning
CHECK_TEXT = "The weekly team lunch moved from Tuesday to Thursday at noon, starting next week."


def sample(pool: Sequence[Mapping[str, Any]], n: int, *, seed: int = 1,
           subjects: Sequence[str] = ()) -> list[dict[str, Any]]:
    """Up to *n* entries, spread across subjects in turn. Each named subject gets at least one; a
    quarter or more match security or machine learning words. The same seed picks the same sample."""
    rng = random.Random(seed)
    entries = [dict(e) for e in pool if str(e.get("text") or "").strip()]
    rng.shuffle(entries)
    chosen: list[dict[str, Any]] = []
    taken: set[tuple[str, str]] = set()

    def take(entry: dict[str, Any], bucket: str) -> None:
        if len(chosen) < n and (entry["table"], entry["id"]) not in taken:
            taken.add((entry["table"], entry["id"]))
            chosen.append({**entry, "bucket": bucket})

    for subject in subjects:
        for entry in entries:
            if (entry.get("subject") or "") == subject.lower():
                take(entry, f"named subject {subject.lower()}")
                break

    def round_robin(candidates: list[dict[str, Any]], quota: int, bucket: str) -> None:
        groups: dict[str, list[dict[str, Any]]] = {}
        for entry in candidates:
            groups.setdefault(entry.get("subject") or "(no subject)", []).append(entry)
        order = sorted(groups, key=lambda s: (-len(groups[s]), s))
        start = len(chosen)
        while len(chosen) - start < quota and any(groups.values()):
            for subject in order:
                if groups[subject] and len(chosen) - start < quota:
                    take(groups[subject].pop(), bucket)

    sensitive = [e for e in entries if SECURITY_OR_ML.search(str(e.get("text") or ""))]
    have = sum(1 for c in chosen if SECURITY_OR_ML.search(str(c.get("text") or "")))
    round_robin([e for e in sensitive if (e["table"], e["id"]) not in taken],
                max(0, -(-n // SENSITIVE_SHARE) - have), "security or machine learning")
    round_robin([e for e in entries if (e["table"], e["id"]) not in taken], n - len(chosen), "across subjects")
    return chosen


def _one_call(transport: Transport, ring: KeyRing, model: str, effort: str, system: str, user: str,
              schema: Mapping[str, Any], max_tokens: int, clock: Callable[[], float]) -> tuple[Reply | None, str | None, float]:
    """One reply from one model, moving to the next key when the API rejects a key."""
    started = clock()
    while True:
        key = ring.take()
        if key is None:
            return None, "no usable API key", clock() - started
        try:
            reply = transport.create(api_key=key.value, model=model, effort=effort, max_tokens=max_tokens,
                                     system=system, user=user, schema=schema)
            return reply, None, clock() - started
        except CallError as exc:
            if exc.kind == "key":
                ring.disable(key.label, str(exc))
                continue
            return None, clean_error(str(exc)), clock() - started


def _judge(reply: Reply | None, error: str | None, model: str, known_subjects: Sequence[str],
           max_tokens: int, seconds: float, text: str = "", *, rate: tuple[float, float] | None = None,
           provider: str = "anthropic") -> dict[str, Any]:
    out: dict[str, Any] = {"seconds": round(seconds, 2)}
    if reply is None:
        return {**out, "outcome": "error", "detail": error}
    out.update(input_tokens=reply.input_tokens, output_tokens=reply.output_tokens,
               cost_usd=cost_usd(reply.model or model, reply.input_tokens, reply.output_tokens, rate=rate,
                                 provider=provider, asked=model))
    if reply.stop_reason == "refusal":
        return {**out, "outcome": "refused", "detail": reply.refusal_category or "no category"}
    if reply.stop_reason == "max_tokens":
        return {**out, "outcome": "error", "detail": f"output cut at {max_tokens} tokens"}
    try:
        clean = enrich.clean_output(json.loads(reply.text), known_subjects, text)
    except (ValueError, TypeError) as exc:
        return {**out, "outcome": "error", "detail": f"unusable output: {clean_error(str(exc))}"}
    masked = json.loads(mask_credentials(json.dumps(clean, ensure_ascii=False))[0])
    return {**out, "outcome": "ok", "output": masked}


def run_compare(entries: Sequence[Mapping[str, Any]], models: Sequence[str], *, transport: Transport,
                keys: Sequence[ApiKey], effort: str, known_subjects: Sequence[str], concurrency: int = 2,
                clock: Callable[[], float] = time.monotonic, provider: str = "anthropic",
                rates: Mapping[str, tuple[float, float]] | None = None) -> dict[str, Any]:
    """Each model on each entry. *rates* are prices from the settings, by model; *provider* is the API called."""
    rates = rates or {}
    ring = KeyRing(keys)
    pairs = [(i, model) for i in range(len(entries)) for model in models]

    def work(pair: tuple[int, str]) -> tuple[int, str, dict[str, Any]]:
        i, model = pair
        reply, error, seconds = _one_call(transport, ring, model, effort, enrich.SYSTEM_PROMPT,
                                          enrich.user_prompt(entries[i], known_subjects), enrich.SCHEMA,
                                          enrich.MAX_TOKENS, clock)
        return i, model, _judge(reply, error, model, known_subjects, enrich.MAX_TOKENS, seconds,
                                str(entries[i].get("text") or ""), rate=rates.get(model), provider=provider)

    results: dict[int, dict[str, Any]] = {i: {} for i in range(len(entries))}
    with ThreadPoolExecutor(max_workers=max(1, concurrency)) as pool:
        for i, model, outcome in pool.map(work, pairs):
            results[i][model] = outcome

    report_entries = []
    for i, entry in enumerate(entries):
        report_entries.append({
            "table": entry["table"], "id": entry["id"], "kind": entry.get("kind"), "subject": entry.get("subject"),
            "bucket": entry.get("bucket"), "text": mask_credentials(str(entry.get("text") or ""))[0],
            "results": results[i],
        })
    return {
        "models": list(models), "effort": effort, "prompt_version": enrich.PROMPT_VERSION,
        "keys": ring.status(), "entries": report_entries, "totals": totals(report_entries, models),
    }


def totals(entries: Sequence[Mapping[str, Any]], models: Sequence[str]) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for model in models:
        rows = [e["results"][model] for e in entries if model in e["results"]]
        refusals: dict[str, int] = {}
        for r in rows:
            if r["outcome"] == "refused":
                refusals[r["detail"]] = refusals.get(r["detail"], 0) + 1
        priced = [r["cost_usd"] for r in rows if r.get("cost_usd") is not None]
        out[model] = {
            "calls": len(rows),
            "ok": sum(r["outcome"] == "ok" for r in rows),
            "refused": sum(r["outcome"] == "refused" for r in rows),
            "errors": sum(r["outcome"] == "error" for r in rows),
            "refusal_categories": refusals,
            "input_tokens": sum(r.get("input_tokens", 0) for r in rows),
            "output_tokens": sum(r.get("output_tokens", 0) for r in rows),
            "cost_usd": round(sum(priced), 4) if priced else None,
            "seconds_per_call": round(sum(r["seconds"] for r in rows) / len(rows), 2) if rows else None,
        }
    return out


def _cell(value: Any) -> str:
    if value is None or value == "" or value == []:
        return ""
    if isinstance(value, list):
        value = "<br>".join(str(v) for v in value)
    return str(value).replace("|", "\\|").replace("\n", "<br>")


def markdown(report: Mapping[str, Any], generated_at: str) -> str:
    models = report["models"]
    entries = report["entries"]
    sensitive = sum(1 for e in entries if e.get("bucket") == "security or machine learning")
    lines = [
        f"# Enrichment compare, {generated_at}",
        "",
        f"Models: {', '.join(models)}. Effort {report['effort']}. Prompt {report['prompt_version']}. "
        f"{len(entries)} entries, {sensitive} of them picked for security or machine learning words.",
        "",
        "## Totals",
        "",
        "| Model | Calls | OK | Refused | Errors | Input tokens | Output tokens | Dollars | Seconds per call |",
        "| --- | --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    for model in models:
        t = report["totals"][model]
        cost = "unknown" if t["cost_usd"] is None else f"{t['cost_usd']:.4f}"
        lines.append(f"| {model} | {t['calls']} | {t['ok']} | {t['refused']} | {t['errors']} | {t['input_tokens']} | "
                     f"{t['output_tokens']} | {cost} | {t['seconds_per_call']} |")
    refusals = [(m, c, n) for m in models for c, n in report["totals"][m]["refusal_categories"].items()]
    if refusals:
        lines += ["", "Refusals by category: " + "; ".join(f"{m} {c} x{n}" for m, c, n in refusals) + "."]
    for n, entry in enumerate(entries, 1):
        text = entry["text"] if len(entry["text"]) <= 600 else entry["text"][:600] + " [...]"
        lines += [
            "",
            f"## {n}. {entry['table']} {entry['id']} · {entry.get('kind')} · subject {entry.get('subject') or 'none'}"
            f" · {entry.get('bucket')}",
            "",
            "> " + text.replace("\n", "\n> "),
            "",
            "| | " + " | ".join(models) + " |",
            "| --- | " + " | ".join("---" for _ in models) + " |",
        ]
        results = entry["results"]

        def row(label: str, pick: Callable[[Mapping[str, Any]], Any]) -> None:
            lines.append(f"| {label} | " + " | ".join(_cell(pick(results.get(m) or {})) for m in models) + " |")

        row("outcome", lambda r: r.get("outcome", "") + (f" ({r['detail']})" if r.get("detail") else ""))
        row("tokens in / out", lambda r: f"{r['input_tokens']} / {r['output_tokens']}" if "input_tokens" in r else "")
        row("dollars", lambda r: "" if r.get("cost_usd") is None else f"{r['cost_usd']:.5f}")
        row("seconds", lambda r: r.get("seconds"))
        for field in ("gist", "subject", "tags", "keywords", "search_queries", "entities", "anchors", "open"):
            row(field, lambda r, f=field: (r.get("output") or {}).get(f))
    return "\n".join(lines) + "\n"


def write_report(report: Mapping[str, Any], out_dir: str | Path, stamp: str, generated_at: str) -> tuple[Path, Path]:
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    md_path = out / f"compare-{stamp}.md"
    json_path = out / f"compare-{stamp}.json"
    md_path.write_text(markdown(report, generated_at), encoding="utf-8")
    json_path.write_text(json.dumps({"generated_at": generated_at, **report}, ensure_ascii=False, indent=2),
                         encoding="utf-8")
    return md_path, json_path


def run_check(models: Sequence[str], *, transport: Transport, keys: Sequence[ApiKey], effort: str,
              clock: Callable[[], float] = time.monotonic, provider: str = "anthropic",
              rates: Mapping[str, tuple[float, float]] | None = None) -> list[dict[str, Any]]:
    """One harmless note to each model: does it answer with output the enrichment can use? *rates* are prices
    from the settings, by model; *provider* is the API called."""
    rates = rates or {}
    ring = KeyRing(keys)
    entry = {"table": "record", "kind": "fact", "created_at": "2026-01-15", "subject": None, "tags": [],
             "text": CHECK_TEXT}
    out = []
    for model in models:
        reply, error, seconds = _one_call(transport, ring, model, effort, enrich.SYSTEM_PROMPT,
                                          enrich.user_prompt(entry, []), enrich.SCHEMA, enrich.MAX_TOKENS, clock)
        result = _judge(reply, error, model, [], enrich.MAX_TOKENS, seconds, CHECK_TEXT, rate=rates.get(model),
                        provider=provider)
        result.pop("output", None)
        out.append({"model": model, **result})
    return out
